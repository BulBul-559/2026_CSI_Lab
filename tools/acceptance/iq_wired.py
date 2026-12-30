"""One-board wired receive-only bench for historical IQ8 and dual-slot candidates.

The original --probe / --capture paths never change application. Use the
separate 'dual' command for a single explicitly authorized CSI → IQ → CSI
round trip with optional receive-only capture. No RF transmit command.
"""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from csi_lab.hardware.iq_mode import ModeError, ModeInfo, ModeTarget, ModeTransaction
from csi_lab.hardware.iq_wired import PROFILES, WiredIQ, select_profile
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed


def record(rx, directory: Path, order: str):
    """Keep diagnostic bytes on failure. Never retry or replace an existing attempt."""
    from csi_lab.signal.iq_h5 import read_capture, write_capture

    directory.mkdir(parents=True, exist_ok=False)
    verified_file = False
    try:
        with rx:
            rx.probe()
            rx.prepare()
            rx.arm()
            rx.capture()
            raw = rx.drain()
        path = directory / "capture.h5"
        write_capture(
            path,
            raw,
            rate_hz=rx.profile.rate_hz,
            center_hz=rx.profile.center_hz,
            order=order,
            metadata={
                "source": "listen",
                "package_id": directory.name,
                "bs": [],
                "order_verified": False,
                "sync": "unknown",
                "review_status": "unreviewed",
                "wire": rx.status(),
            },
        )
        restored, meta = read_capture(path)
        if restored != raw or meta["wire"]["sha256"] != rx.status()["sha256"]:
            raise ValueError("独立 H5 回读核验失败")
        verified_file = True
    finally:
        result = {**rx.status(), "h5_verified": verified_file}
        with (directory / "status.json").open("x", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, ensure_ascii=False)
        if not verified_file and rx.received():
            with (directory / "unverified.partial").open("xb") as handle:
                handle.write(rx.received())
    return result


def dual_plan(
    local,
    mac,
    reports,
    profile=None,
    center_hz=None,
    order=None,
    *,
    stream_bench=False,
    blocks_bench=False,
):
    """No serial access. Bind the enrollment to the selected build artifacts."""
    from .iq_blocks_overlay import MARKERS as BLOCK_MARKERS
    from .iq_blocks_overlay import SHORT_MARKER
    from .iq_build_bench import MARKERS
    from .iq_build_s31_core import IQ_SHA256, distinct_iq_digest
    from .iq_build_s31_core import MARKER as CORE_MARKER
    from .iq_dual_build import COMMANDS, IQ_MARKERS, SLOTS, STREAM_MARKERS, TABLE_SHA256

    board = local.boards.get(mac)
    if not board or board.bridge or board.csi_elf == board.iq_elf:
        raise ValueError("仅支持独立、已登记且双槽不同的板卡")
    target = board.model.lower()
    pair = json.loads((reports / f"{target}-pair.json").read_bytes())
    sync = pair.get("sync_bench", False)
    core = pair.get("s31_core_reset", False)
    short = pair.get("short_blocks", False)
    iq_digest = pair.get("iq", {}).get("sha256")
    if (
        pair.get("target") != target
        or pair.get("partition_sha256") != TABLE_SHA256
        or type(sync) is not bool
        or type(core) is not bool
        or type(short) is not bool
        or (short and not (core and blocks_bench))
        or (
            core
            and (
                target != "s31"
                or sync
                or stream_bench
                or blocks_bench != short
                or board.iq_reset != "software"
                or (not short and iq_digest != IQ_SHA256)
                or (short and not distinct_iq_digest(iq_digest))
            )
        )
        or pair.get("stream_bench", False) is not stream_bench
        or pair.get("blocks_bench", False) is not blocks_bench
        or (stream_bench and blocks_bench)
        or any(
            k.endswith("_bench")
            and k not in ("stream_bench", "sync_bench", "blocks_bench")
            for k in pair
        )
        or (
            (stream_bench or blocks_bench)
            and (target != "s31" or sync or profile is not None)
        )
    ):
        raise ValueError("构建目标或分区表不符")
    for app, elf in (("csi", board.csi_elf), ("iq", board.iq_elf)):
        image = pair.get(app, {})
        expected = COMMANDS + (IQ_MARKERS[target] if app == "iq" else ("@LAB ",))
        # The S31 sync bench uses the regular IQ app and an experimental CSI TX.
        if sync and (target == "c5" or app == "csi"):
            expected += MARKERS[app]
        if core and app == "csi":
            expected += (CORE_MARKER,)
        if stream_bench and app == "iq":
            expected += STREAM_MARKERS
        if blocks_bench and app == "iq":
            expected += BLOCK_MARKERS
            if short:
                expected += (SHORT_MARKER,)
        if (
            image.get("elf_sha256") != elf
            or image.get("offset") != SLOTS[app]
            or image.get("commands") != list(expected)
        ):
            raise ValueError("双应用摘要、槽位或指令集不符")
    plan = {
        "mac": mac,
        "model": board.model,
        "csi_elf": board.csi_elf,
        "iq_elf": board.iq_elf,
        "sync_bench": sync,
        **({"s31_core_reset": True} if core else {}),
        **({"stream_bench": True} if stream_bench else {}),
        **({"blocks_bench": True} if blocks_bench else {}),
        **({"short_blocks": True} if short else {}),
        "profile": profile,
    }
    if profile is not None:
        if sync:
            raise ValueError("同步专用构建仅支持纯切换")
        p = select_profile(profile, center_hz)
        if (
            p.board != board.model
            or p.baud != speed(board.model, "iq")
            or order not in ("IQ", "QI")
        ):
            raise ValueError("须选择匹配型号的双槽有线档位并指定试探字节序")
        plan.update(
            order=order, center_hz=p.center_hz, sample_count=p.pairs, rate_hz=p.rate_hz
        )
    elif center_hz is not None or order is not None:
        raise ValueError("纯切换不设置频率或字节序")
    return plan


def dual_preflight(local, plan):
    """Read MINFO only. Never tune, arm, switch or trigger from a probe."""
    info = ModeInfo.parse(local.exchange(plan["mac"], b"MINFO\n", 2))
    if (
        info.mac != plan["mac"]
        or not info.idle
        or info.state != "valid"
        or info.running != "csi"
        or info.running_elf != plan["csi_elf"]
        or info.other_elf != plan["iq_elf"]
    ):
        raise ModeError("初始或恢复状态不是已登记的空闲 CSI 双应用")
    return info


def _private(path, data):
    if not isinstance(data, bytes):
        data = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
    fd = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
    )
    with os.fdopen(fd, "wb") as stream:
        if stream.write(data) != len(data):
            raise OSError("未完整保存台架证据")
        stream.flush()
        os.fsync(stream.fileno())


def _capture_once(local, report, observed, out):
    plan = report["plan"]
    board = local.boards[observed.mac]
    rx = WiredIQ(
        local.resolve(board),
        board.serial,
        plan["profile"],
        mac=board.mac,
        iq_elf=board.iq_elf,
        center_hz=plan["center_hz"],
        ports=local.ports,
        opener=local.open,
    )
    try:
        with rx:
            if rx.probe()["boot"] != observed.boot:
                raise ModeError("IQ 启动实例已改变")
            rx.prepare()
            rx.arm()
            rx.capture()
            raw = rx.drain()
        path = out / "capture.iq8"
        _private(path, raw)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != rx.status()["sha256"]:
            raise OSError("原始 IQ 文件回读不符")
        report.update(file=path.name, file_verified=True)
    finally:
        status = rx.status()
        status.pop("usb_serial", None)
        report["capture"] = status
        if not report.get("file_verified") and rx.received():
            _private(out / "unverified.partial", rx.received())


def _same_mode(local, plan, info, permitted):
    """Use a new transaction, not the previous transaction's cached result."""

    class ReadOnly:
        def exchange(self, mac, request, timeout):
            if request != b"MINFO\n":
                raise ModeError("同目标复查试图修改板端状态")
            return local.exchange(mac, request, timeout)

    target = ModeTarget(
        info.mac, info.boot, info.running, plan["csi_elf"], plan["iq_elf"]
    )
    txn = ModeTransaction(ReadOnly(), generation=2, authorized=permitted)
    answer = txn.switch([target])[info.mac]
    if (
        answer.status != "unchanged"
        or answer.original != info
        or answer.observed != info
    ):
        raise ModeError("同目标复查发现重启或应用身份变化")
    return asdict(answer)


def dual_execute(
    local,
    plan,
    boot,
    out,
    *,
    stream_capture=None,
    blocks_capture=None,
    check_repeat=False,
):
    """Caller holds PortGuard throughout. An uncertain trigger stays isolated."""
    mac = plan["mac"]
    if check_repeat and (plan["profile"] or stream_capture or blocks_capture):
        raise ValueError("同目标复查仅用于纯切换试验")
    if bool(plan.get("stream_bench")) != callable(stream_capture):
        raise ValueError("长流实验必须使用独立的受限采集入口")
    if bool(plan.get("blocks_bench")) != callable(blocks_capture) or (
        blocks_capture and stream_capture
    ):
        raise ValueError("分块实验必须使用独立的受限采集入口")
    before = dual_preflight(local, plan)
    if before.boot != boot:
        raise PermissionError("预检后启动实例已改变")
    target = ModeTarget(mac, boot, "iq", plan["csi_elf"], plan["iq_elf"])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {
        "plan": plan,
        "before": asdict(before),
        "restored": False,
        "success": False,
        "order_verified": False,
        "silence_verified": False,
        "sync": "unknown",
    }
    _private(out / "reservation.json", report)
    started = monotonic()
    # Includes two bounded switch transactions and the longest supported
    # S31 UART read. No indefinite authorization, retry or periodic capture.
    deadline = monotonic() + 260
    txn = ModeTransaction(
        local, generation=1, authorized=lambda: monotonic() < deadline
    )
    try:
        result = txn.switch([target])[mac]
        report["switch"] = asdict(result)
        if check_repeat:
            report["switch_s"] = monotonic() - started
        if result.status != "confirmed":
            raise ModeError(result.error or result.status)
        if check_repeat:
            report["repeat_iq"] = _same_mode(
                local, plan, result.observed, txn.authorized
            )
        if stream_capture:
            stream_capture(local, report, result.observed, out)
        elif blocks_capture:
            blocks_capture(local, report, result.observed, out)
            record = report["capture"]
            if not record["verified"] or not record["released"] or record["abandoned"]:
                raise ValueError("分块回读或板端释放未确认，停止切换")
        elif plan["profile"]:
            _capture_once(local, report, result.observed, out)
        # Never initiate recovery until the entire payload and its evidence
        # survive a durable write. An interrupted read can still be streaming.
        _private(out / "before-recovery.json", report)
        restoring = monotonic()
        restore = txn.restore()[mac]
        report["recovery"] = asdict(restore)
        if check_repeat:
            report["restore_s"] = monotonic() - restoring
        if restore.status != "confirmed":
            raise ModeError(restore.error or restore.status)
        after = dual_preflight(local, plan)
        report["after"] = asdict(after)
        if after != restore.observed or after.boot == before.boot:
            raise ModeError("恢复检查时启动实例不符")
        if check_repeat:
            report["repeat_csi"] = _same_mode(local, plan, after, txn.authorized)
            report["elapsed_s"] = monotonic() - started
        report.update(
            success=stream_capture is None or report["stream"]["complete"],
            restored=True,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        report["error"] = str(exc)[:240]
    finally:
        _private(out / "result.json", report)
    return report


def switch_trials(local, plan, boot, out, count):
    """One bounded switch-only series. Stop at the first uncertain round."""
    if (
        type(count) is not int
        or not 1 <= count <= 20
        or plan.get("profile") is not None
        or plan.get("sync_bench")
    ):
        raise ValueError("仅支持 1–20 轮独立有线纯切换，不允许采样或同步")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    seen = {boot}
    for i in range(count):
        result = dual_execute(
            local, plan, boot, out / f"trip-{i + 1:02}", check_repeat=True
        )
        if not result["success"]:
            return False
        for key in ("switch", "recovery"):
            boot = result[key]["observed"]["boot"]
            if boot in seen:
                raise ModeError("跨轮启动标识重复")
            seen.add(boot)
    return True


def dual_cli(argv):
    p = argparse.ArgumentParser(
        description="单板有线台架。默认只检查本地清单，不打开串口。", allow_abbrev=False
    )
    p.add_argument("bindings", type=Path)
    p.add_argument("--reports", type=Path, default=Path("output/iq-dual"))
    p.add_argument("--mac", required=True)
    p.add_argument("--epoch", help="本机当前 Hub 的串口互斥标识")
    p.add_argument(
        "--profile",
        choices=[key for key, v in PROFILES.items() if v.baud != 115200],
        help="设置后切入 IQ 接收一窗，否则只验证切换",
    )
    p.add_argument("--center-hz", type=int)
    p.add_argument("--order", choices=["IQ", "QI"])
    p.add_argument("--out", type=Path, help="全新的私有输出目录")
    p.add_argument(
        "--switch-trials",
        type=int,
        choices=range(1, 21),
        help="纯切换往返次数，每次复核两个同目标请求",
    )
    group = p.add_mutually_exclusive_group()
    group.add_argument("--preflight", action="store_true", help="仅查询 MINFO")
    group.add_argument(
        "--execute", metavar="CSI_BOOT", help="使用刚预检的启动标识确认本次操作"
    )
    args = p.parse_args(argv)
    if args.switch_trials and (not args.execute or args.profile):
        p.error("批量往返必须指定 --execute 且不得指定采样档位")
    if (args.preflight or args.execute is not None) and not (args.epoch or "").strip():
        p.error("访问设备必须提供当前 Hub 的 --epoch")
    if args.execute is not None and (
        args.out is None
        or len(args.execute) != 16
        or any(c not in "0123456789abcdef" for c in args.execute)
    ):
        p.error("执行必须提供 16 位小写启动标识和新的 --out 目录")
    local = LocalModes(
        Enrollment.model_validate_json(args.bindings.read_bytes()).devices
    )
    plan = dual_plan(
        local, args.mac, args.reports, args.profile, args.center_hz, args.order
    )
    print(json.dumps(plan))
    if not args.preflight and args.execute is None:
        return
    with PortGuard(args.epoch):
        if args.preflight:
            print(json.dumps(asdict(dual_preflight(local, plan))))
            return
        if args.switch_trials:
            if not switch_trials(
                local, plan, args.execute, args.out, args.switch_trials
            ):
                raise SystemExit(1)
            print(args.out)
            return
        report = dual_execute(local, plan, args.execute, args.out)
    print(args.out / "result.json")
    if not report["success"]:
        raise SystemExit(1)


def main():
    if sys.argv[1:2] == ["dual"]:
        return dual_cli(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true", help="只检查接线和应用应答")
    mode.add_argument("--capture", action="store_true", help="在独占串口接收 IQ8 数据")
    parser.add_argument("--port", required=True)
    parser.add_argument("--usb-serial", required=True)
    parser.add_argument("--mac", help="候选固件的已登记板卡 MAC，12 位小写十六进制")
    parser.add_argument("--iq-elf", help="候选镜像 ELF SHA-256，64 位小写十六进制")
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument(
        "--center-hz",
        type=int,
        help="C5 UART 可选 2412/2437/2462/5785 MHz，S31 固定 2462 MHz。参数单位为 Hz，探测时不调谐",
    )
    parser.add_argument(
        "--order", choices=("IQ", "QI"), help="仅作试探显示，不视为已标定"
    )
    parser.add_argument(
        "--output-dir", type=Path, help="新建目录，保留每次的状态与核验数据"
    )
    parser.add_argument(
        "--repeat", type=int, default=1, help="1–100 次完整回读，任一失败即停止"
    )
    args = parser.parse_args()
    try:
        profile = select_profile(args.profile, args.center_hz)
    except ValueError as exc:
        parser.error(str(exc))
    if (args.profile.endswith("-uart4m") or args.mac or args.iq_elf) and not (
        args.mac and args.iq_elf
    ):
        parser.error("候选应用须指定 --mac 和 --iq-elf")
    if args.capture and not (args.output_dir and args.order):
        parser.error("采集需要 --output-dir 和 --order")
    if not 1 <= args.repeat <= 100 or (args.probe and args.repeat != 1):
        parser.error("--repeat 仅用于采集，须介于 1 和 100")
    if args.capture:
        args.output_dir.mkdir(parents=True, exist_ok=False)
    for i in range(args.repeat):
        rx = WiredIQ(
            args.port,
            args.usb_serial,
            args.profile,
            mac=args.mac,
            iq_elf=args.iq_elf,
            center_hz=profile.center_hz,
        )
        if args.probe:
            with rx:
                rx.probe()
            result = rx.status()
        else:
            result = record(rx, args.output_dir / f"attempt-{i + 1:03}", args.order)
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
