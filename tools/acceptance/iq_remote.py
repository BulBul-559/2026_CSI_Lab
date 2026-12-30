"""One CH11 C5 B passive snapshot through C5 A's dedicated LM1 bridge.

Default: offline checks. --preflight uses radio MINFO. --execute sends one
snapshot request and, only after verified persistence, one release. This is
a lab-only test with management traffic, not a silent or synchronized capture.
No wired path to B, retransmission of mutations, recovery after ambiguity or
registration as an accepted station measurement.
"""

import argparse
import hashlib
import json
import re
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from secrets import randbelow
from time import monotonic, sleep
from uuid import uuid4

from csi_lab.board_info import SERIALS
from csi_lab.hardware import iq_air_window
from csi_lab.hardware.iq_anchor import PAIRS, RATE, Endpoint
from csi_lab.hardware.iq_blocks import Segment
from csi_lab.hardware.iq_mode import ModeInfo, ModeTarget, ModeTransaction
from csi_lab.hardware.iq_remote import READ_SECONDS, FrozenSnapshot
from csi_lab.hardware.iq_wired import reserve_input_buffer
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed

from . import iq_bridge, iq_build_mode, iq_dual_build, iq_remote_manifest
from .iq_anchor import fingerprint, scoped_ticket
from .iq_he import _read
from .iq_wired import _private

SCOPE = "c5-remote-passive-ch11/1"
ERRORS = (
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    IndexError,
    KeyError,
    AttributeError,
)


@dataclass(frozen=True)
class Route:
    local: LocalModes
    mac: str
    bridge_report: Path
    leaf_report: Path


def _need(condition):
    if not condition:
        raise ValueError("远端快照核验失败")


def link(cfg, mac, bridge_report, leaf_report, **kwargs):
    route = Route(
        iq_bridge.link(cfg, mac, **kwargs), mac, Path(bridge_report), Path(leaf_report)
    )
    _plan(route)
    return route


def _plan(route):
    """Use public capability markers and pin both image pairs, not key files."""
    local = route.local
    leaf = local.leaves[route.mac]
    via = local.boards[leaf.via]
    _need(
        len(local.boards) == len(local.leaves) == 1
        and leaf.mac == route.mac
        and via.mac == leaf.via
        and via.bridge is True
        and via.model == leaf.model == "C5"
        and SERIALS.get(via.serial) == 0
    )
    bridge = _read(route.bridge_report)
    receiver = _read(route.leaf_report)
    group = bridge["mode_group"]
    _need(
        re.fullmatch("[0-9a-f]{32}", group)
        and receiver["retained_bench"] is True
        and receiver["iram_drain"] is True
        and receiver["priority_plan"] is True
        and receiver["trace_plan"] is True
        and receiver["anchor_ninth_pairs"] == 8640
        and tuple(receiver["anchor_tail"]) == iq_dual_build.PRIORITY_TAIL
        and "retained_bench" not in bridge
    )
    for pair, board, app in ((bridge, via, "csi"), (receiver, leaf, "iq")):
        _need(
            pair["target"] == "c5"
            and pair["partition_sha256"] == iq_dual_build.TABLE_SHA256
            and pair["radio_app"] == app
            and pair["mode_group"] == pair["radio_group"] == group
            and pair["mode_bench"] is True
            and pair["remote_snapshot"] is True
            and pair["air_window"] is True
            and not any(
                k in pair for k in ("sync_bench", "blocks_bench", "stream_bench")
            )
            and pair["csi"]["elf_sha256"] == board.csi_elf
            and pair["iq"]["elf_sha256"] == board.iq_elf
            and board.csi_elf != board.iq_elf
        )
        for role in ("csi", "iq"):
            commands = pair[role]["commands"]
            _need(
                pair[role]["offset"] == iq_dual_build.SLOTS[role]
                and isinstance(commands, list)
                and all(isinstance(x, str) for x in commands)
            )
            if role == app:
                required = iq_remote_manifest._markers(app)
            else:
                required = (
                    *iq_dual_build.COMMANDS,
                    *(("@LAB ",) if role == "csi" else ()),
                    *iq_build_mode.MARKERS[role],
                )
            _need(set(commands) == set(required))
    return {
        "scope": SCOPE,
        "via": via.mac,
        "leaf": leaf.mac,
        "bridge_manifest": fingerprint(bridge),
        "leaf_manifest": fingerprint(receiver),
        "channel": 11,
        "center_hz": 2462000000,
        "rate_hz": RATE,
        "sample_count": PAIRS,
        "read_deadline_s": READ_SECONDS,
        "lease_s": 60,
        "order_verified": False,
        "silence_verified": False,
        "sample_sync_verified": False,
    }


def _before(route, epoch):
    plan = _plan(route)
    before, bridge = iq_bridge._probe(route.local, route.mac, refresh=True)
    identity = {
        "plan": plan,
        "before": asdict(before),
        "bridge_before": asdict(bridge),
        "guard_epoch_sha256": fingerprint(epoch),
    }
    binding = route.local.boards[bridge.mac].model_dump()
    return identity, scoped_ticket(epoch, [identity, binding])


def preflight(route, epoch):
    _need(epoch.strip())
    with PortGuard(epoch), route.local.lock:
        return _before(route, epoch)[1]


def _checkpoint(path, report):
    _private(path, report)
    expected = fingerprint(report)
    _need(fingerprint(_read(path)) == expected)
    return expected


def _snapshot(bridge, obs, report, out, allowed, reservation):
    bridge.expect("csi")
    report["stage"] = "before_snapshot"
    prepared = _checkpoint(out / "before-snapshot.json", report)
    shot = FrozenSnapshot(bridge, obs, report, allowed, clock=monotonic, wait=sleep)

    def segment_for_crc(crc):
        return Segment(
            session=report["guard_epoch_sha256"],
            run=report["run_id"],
            round_id=str(report["round_no"]),
            item=fingerprint(report["plan"]),
            segment=crc,
            device=obs.mac,
            boot=obs.boot,
            generation=1,
            size=iq_air_window.SIZE,
            payload=iq_air_window.PAYLOAD,
        )

    try:
        raw = shot.read(segment_for_crc)
    except ERRORS:
        prefix = shot.reader.received_prefix() if shot.reader else b""
        if prefix:
            _private(out / "wireless.partial", prefix)
            report["unverified_prefix_bytes"] = len(prefix)
        raise
    crc = report["status_before"]["crc32"]
    report["stage"] = "storage"
    path = out / "wireless.iq8"
    saved = shot.reader.save(path, shot.receipt)
    report["capture"] = {
        "file": path.name,
        "bytes": len(raw),
        "crc32": crc,
        "sha256": saved.sha256,
        "sample_count": PAIRS,
        "rate_hz": RATE,
        "channel": 11,
        "board": "C5",
        "signature": 1,
    }
    report["storage_confirmed"] = True
    shot.verify_held()
    report["stage"] = "before_release"
    _checkpoint(out / "before-release.json", report)
    _need(
        fingerprint(_read(out / "reservation.json")) == reservation
        and fingerprint(_read(out / "before-snapshot.json")) == prepared
        and not path.is_symlink()
        and path.is_file()
        and path.stat().st_nlink == 1
        and path.stat().st_size == len(raw)
        and path.read_bytes() == raw
        and saved.sha256 == hashlib.sha256(raw).hexdigest()
    )
    shot.release(saved)


def _run(route, report, out, allowed, reservation):
    local, mac = route.local, route.mac
    leaf = local.leaves[mac]
    bridge = local.boards[leaf.via]
    target = ModeTarget(mac, report["before"]["boot"], "iq", leaf.csi_elf, leaf.iq_elf)
    txn = ModeTransaction(local, generation=1, authorized=allowed)
    report.update(stage="switch", recovery_deferred=True)
    switched = txn.switch([target])[mac]
    report["switch"] = asdict(switched)
    _need(
        switched.status == "confirmed"
        and asdict(switched.original) == report["before"]
        and asdict(local.observed[bridge.mac]) == report["bridge_before"]
    )
    obs = switched.observed
    report["stage"] = "bridge"
    with closing(local.open(local.resolve(bridge), speed(bridge.model, "csi"))) as port:
        port.timeout, port.write_timeout = 0.1, 0.5
        reserve_input_buffer(port)
        ep = Endpoint(port, ModeInfo(**report["bridge_before"]), "C5")
        _snapshot(ep, obs, report, out, allowed, reservation)
    report["stage"] = "idle"
    _need(allowed())
    current = ModeInfo.parse(local.exchange(mac, b"MINFO\n", 2))
    _need(
        current == obs and asdict(local.observed[bridge.mac]) == report["bridge_before"]
    )
    report.update(released=True, idle_after_release=asdict(current))
    _checkpoint(out / "after-release.json", report)
    report["stage"] = "restore"
    restore = txn.restore()[mac]
    report["recovery"] = asdict(restore)
    _need(allowed() and restore.status == "confirmed" and restore.original == obs)
    after, bridge_after = iq_bridge._probe(local, mac, refresh=False)
    report.update(after=asdict(after), bridge_after=asdict(bridge_after))
    _need(
        after == restore.observed
        and len({report["before"]["boot"], obs.boot, after.boot}) == 3
        and report["bridge_after"] == report["bridge_before"]
    )
    report.update(success=True, restored=True, recovery_deferred=False, stage="done")


def execute(route, epoch, ticket, out, *, release_saved=False):
    _need(
        release_saved is True
        and epoch.strip()
        and re.fullmatch(r"[a-f0-9]{16}\.[a-f0-9]{64}", ticket)
        and ticket.startswith(fingerprint(epoch)[:16] + ".")
    )
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    started = monotonic()
    report = {
        "scope": SCOPE,
        "run_id": uuid4().hex,
        "round_no": randbelow(2147483647) + 1,
        "stage": "preflight",
        "success": False,
        "restored": False,
        "released": False,
        "storage_confirmed": False,
        "readback_verified": False,
    }
    try:
        with PortGuard(epoch), route.local.lock:
            before, current = _before(route, epoch)
            _need(current == ticket)
            report.update(before)
            report["stage"] = "reservation"
            reservation = _checkpoint(out / "reservation.json", report)
            _run(route, report, out, lambda: monotonic() < started + 125, reservation)
    except KeyboardInterrupt:
        report.update(success=False, error="INTERRUPTED")
    except ERRORS:
        # A device can echo a request, paths or identifiers. Log fixed stages only.
        report.update(success=False, error=report["stage"].upper() + "_UNCONFIRMED")
    finally:
        report["elapsed_s"] = round(monotonic() - started, 6)
        _checkpoint(out / "result.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--mac", required=True)
    parser.add_argument("--bridge-report", type=Path, required=True)
    parser.add_argument("--leaf-report", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--release-saved", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight", action="store_true", help="无线查询 MINFO")
    action.add_argument("--execute", metavar="TICKET", help="请求一次 CH11 快照")
    args = parser.parse_args(argv)
    run = args.execute is not None
    if (
        not args.epoch.strip()
        or run != args.release_saved
        or run != (args.out is not None)
    ):
        parser.error("仅执行时须指定 --out 和 --release-saved，--epoch 不得为空")
    try:
        cfg = Enrollment.model_validate_json(args.bindings.read_bytes())
        route = link(cfg, args.mac, args.bridge_report, args.leaf_report)
        if args.preflight:
            print(preflight(route, args.epoch))
        elif run:
            result = execute(
                route, args.epoch, args.execute, args.out, release_saved=True
            )
            print(
                json.dumps(
                    {
                        k: result[k]
                        for k in (
                            "stage",
                            "success",
                            "storage_confirmed",
                            "readback_verified",
                            "released",
                            "restored",
                        )
                    }
                )
            )
            return int(not result["success"])
        else:
            print(json.dumps({"scope": SCOPE, "offline": True}))
    except ERRORS:
        parser.error("请核对专用镜像、桥与无线叶节点绑定、代次、预检及全新输出目录")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
