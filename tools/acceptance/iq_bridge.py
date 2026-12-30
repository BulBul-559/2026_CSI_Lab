"""One CH11 bridge maintenance round trip. No IQ trigger or payload transfer."""

import argparse
import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from time import monotonic

from csi_lab.hardware.iq_mode import ModeError, ModeInfo, ModeTarget, ModeTransaction
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes
from tools.acceptance.iq_wired import _private


def link(cfg, mac, **kwargs):
    if (
        len(cfg.devices) != 1
        or len(cfg.wireless_controls) != 1
        or cfg.wireless_controls[0].mac != mac
        or not cfg.devices[0].bridge
        or cfg.devices[0].csi_elf == cfg.devices[0].iq_elf
    ):
        raise ValueError("需要一块专用 UART 桥和唯一匹配的 C5 B 无线叶节点")
    local = LocalModes(cfg.devices, leaves=cfg.wireless_controls, **kwargs)
    # Keep both locks over the entire trial. LocalModes.exchange takes this
    # process-local lock again for each command. The epoch lock is external.
    local.lock = RLock()
    return local


def _probe(local, mac, *, refresh):
    leaf = local.leaves[mac]
    info = ModeInfo.parse(local.exchange(mac, b"MINFO\n", 2, refresh_bridge=refresh))
    bridge = local.observed[leaf.via]
    if (
        info.mac != mac
        or info.running != "csi"
        or info.state != "valid"
        or not info.idle
        or (info.running_elf, info.other_elf) != (leaf.csi_elf, leaf.iq_elf)
        or local.routes.get(mac) != bridge.boot
    ):
        raise ModeError("MODE_PREFLIGHT_MISMATCH")
    return info, bridge


def _before(local, mac, epoch):
    before, bridge = _probe(local, mac, refresh=True)
    proof = {
        "before": asdict(before),
        "bridge_before": asdict(bridge),
        "channel": 11,
        "operation": "wireless-csi-iq-csi/1",
    }
    binding = local.boards[bridge.mac]
    payload = json.dumps(
        [proof, binding.model_dump(), epoch], sort_keys=True, separators=(",", ":")
    )
    proof["fingerprint"] = hashlib.sha256(payload.encode()).hexdigest()
    return proof


def preflight(local, mac, epoch):
    with PortGuard(epoch), local.lock:
        return _before(local, mac, epoch)


def execute(local, mac, epoch, fingerprint, out):
    if not re.fullmatch("[0-9a-f]{64}", fingerprint):
        raise ValueError("需要本轮预检的 64 位小写指纹")
    leaf = local.leaves[mac]
    report = {
        "mac": mac,
        "via": leaf.via,
        "bridge_model": local.boards[leaf.via].model,
        "requested_fingerprint": fingerprint,
        "success": False,
        "restored": False,
        "scope": "mode_only",
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    _private(out / "reservation.json", report)
    started = monotonic()
    deadline = started + 90
    try:
        with PortGuard(epoch), local.lock:
            report.update(_before(local, mac, epoch))
            if fingerprint != report["fingerprint"]:
                raise ModeError("MODE_PREFLIGHT_CHANGED")
            _private(out / "before.json", report)
            before = report["before"]
            bridge = report["bridge_before"]
            target = ModeTarget(mac, before["boot"], "iq", leaf.csi_elf, leaf.iq_elf)
            txn = ModeTransaction(
                local, generation=1, authorized=lambda: monotonic() < deadline
            )
            t = monotonic()
            switch = txn.switch([target])[mac]
            report.update(switch=asdict(switch), switch_s=monotonic() - t)
            if switch.status != "confirmed":
                raise ModeError(switch.error or switch.status)
            if asdict(switch.original) != before:
                raise ModeError("MODE_ORIGINAL_CHANGED")
            t = monotonic()
            restore = txn.restore()[mac]
            report.update(recovery=asdict(restore), restore_s=monotonic() - t)
            if restore.status != "confirmed":
                raise ModeError(restore.error or restore.status)
            after, current_bridge = _probe(local, mac, refresh=False)
            report.update(after=asdict(after), bridge_after=asdict(current_bridge))
            if (
                after != restore.observed
                or restore.original != switch.observed
                or len({before["boot"], switch.observed.boot, after.boot}) != 3
                or report["bridge_after"] != bridge
            ):
                raise ModeError("MODE_RECOVERY_MISMATCH")
            report.update(success=True, restored=True)
    except (OSError, ModeError, ValueError) as exc:
        report["error"] = str(exc)[:240]
    finally:
        report["elapsed_s"] = monotonic() - started
        _private(out / "result.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--mac", required=True)
    parser.add_argument("--out", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true", help="主动发送无线 MINFO")
    mode.add_argument("--execute", metavar="FINGERPRINT")
    args = parser.parse_args(argv)
    if not args.epoch.strip() or (args.execute is None) != (args.out is None):
        parser.error("仅执行时需要 --out，--epoch 不能为空")
    try:
        cfg = Enrollment.model_validate_json(args.bindings.read_bytes())
        local = link(cfg, args.mac)
    except (OSError, ValueError):
        parser.error("请检查私有绑定文件、桥标志、无线目标和设备身份")
    try:
        if args.execute is not None:
            result = execute(local, args.mac, args.epoch, args.execute, args.out)
            print(args.out / "result.json")
            if not result["success"]:
                raise SystemExit(1)
        elif args.preflight:
            print(json.dumps(preflight(local, args.mac, args.epoch)))
        else:
            print(
                json.dumps(
                    {"mac": args.mac, "via": cfg.devices[0].mac, "offline": True}
                )
            )
    except (OSError, ModeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
