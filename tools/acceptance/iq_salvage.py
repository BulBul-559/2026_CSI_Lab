"""Read a frozen C5 IQB1 segment after an interrupted UART transfer.

The original trial remains failed. No mode change, release, capture, TX,
station import or writes under the original directory are supported here.
"""

import argparse
import json
from contextlib import closing
from pathlib import Path
from time import monotonic

from csi_lab.hardware.iq_anchor import Endpoint
from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.hardware.iq_wired import reserve_input_buffer
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed

from . import iq_retained_read
from .iq_anchor import fingerprint, layout, scoped_ticket
from .iq_events import _check_reservation, _require
from .iq_he import _read
from .iq_report import _application, _transition


def source(local, root, reports, mac, epoch):
    """Recreate the enrolled bench profile without contacting any board."""
    result = _read(root / "result.json")
    initial = _read(root / "reservation.json")
    _check_reservation(initial, result)
    _require(
        bool(epoch)
        and result.get("guard_epoch_sha256") == fingerprint(epoch)
        and result.get("recovery_deferred") is True
        and result.get("restored") is False
        and result.get("retention", {}).get(mac, {}).get("released") is not True
        and not result["round"].get("stop_unconfirmed"),
        "NOT_DEFERRED_OR_UNCONFIRMED_STOP",
    )
    plan = result["plan"]
    board = local.boards[mac]
    _require(
        board.model == "C5"
        and not board.bridge
        and mac in plan["rx"]
        and plan.get("retained_bench") is True
        and "ERR IHGET" in _read(reports / "c5-pair.json")["iq"]["commands"],
        "C5_RETAINED_READ_REQUIRED",
    )
    schedule = plan["schedule_us"]
    slots = [s for s in (schedule[1], schedule[3]) if s]
    rebuilt = layout(
        local,
        plan["tx"],
        plan["rx"],
        reports,
        slots,
        plan.get("rx_lead_us", 0),
        tx_origin=plan.get("tx_origin"),
    )
    _require(
        fingerprint(rebuilt)
        == fingerprint({k: v for k, v in plan.items() if k != "published"})
        and result["round"]["plan_hash"] == fingerprint(plan)
        and result["round"]["run_id"] == result["run_id"],
        "PLAN_CHANGED",
    )
    # Match all roles to the original configuration while offline. Only the
    # requested C5 may be opened, even if another receiver is unavailable.
    for role in [plan["tx"], *plan["rx"]]:
        device = local.boards[role]
        image = {"mac": role, "csi_elf": device.csi_elf, "iq_elf": device.iq_elf}
        observed = result["before"][role]
        _require(_application(image, observed, "csi"), "IMAGE_CHANGED")
        if role != plan["tx"]:
            observed = _transition(image, result["switch"][role], observed, "iq")
        _require(observed["boot"] == result["round"]["members"][role], "BOOT_CHANGED")
    return board, ModeInfo(**result["switch"][mac]["observed"]), result


def read_frozen(local, root, reports, mac, epoch, *, ticket=None, dest=None):
    if (ticket is None) != (dest is None):
        raise ValueError("补读需要一份预检凭据和新的保存目录")
    if dest is not None:
        _require(
            not dest.exists()
            and not dest.is_symlink()
            and not dest.resolve().is_relative_to(root.resolve(strict=True)),
            "SEPARATE_NEW_DIRECTORY_REQUIRED",
        )
    board, info, result = source(local, root, reports, mac, epoch)
    with (
        PortGuard(epoch),
        closing(local.open(local.resolve(board), speed("C5", "iq"))) as wire,
    ):
        wire.timeout, wire.write_timeout = 0.1, 0.5
        reserve_input_buffer(wire)
        ep = Endpoint(wire, info, "C5")
        status = iq_retained_read.probe(ep, result)
        expected = scoped_ticket(epoch, [board.serial, fingerprint(result), status])
        if ticket is None:
            return expected
        if ticket != expected:
            raise PermissionError("预检后接收板、缓存或记录发生变化")
        deadline = monotonic() + 30
        return iq_retained_read.recover(
            ep, result, dest, allowed=lambda: monotonic() < deadline
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--rx", required=True)
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("--epoch", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preflight", action="store_true")
    group.add_argument("--read", metavar="PREFLIGHT_HASH")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if bool(args.read) != (args.out is not None):
        parser.error("仅 --read 必须指定 --out")
    try:
        local = LocalModes(
            Enrollment.model_validate_json(args.bindings.read_bytes()).devices
        )
        result = read_frozen(
            local,
            args.trial,
            args.reports,
            args.rx,
            args.epoch,
            ticket=args.read,
            dest=args.out,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RuntimeError,
        IndexError,
    ):
        parser.error("补读中止。保持供电，核对独占端口、板卡启动实例、缓存与本轮证据。")
    if args.preflight:
        print(result)
    else:
        print(
            json.dumps(
                {k: result[k] for k in ("bytes", "sha256", "retries", "released")}
            )
        )


if __name__ == "__main__":
    main()
