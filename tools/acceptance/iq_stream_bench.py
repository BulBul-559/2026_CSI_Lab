"""Private S31 stream-bench. Default is an offline manifest check.

Requires the explicitly built S31 --stream-bench IQ slot and direct .89/.90
Gigabit Ethernet. --nic-mac is the local .89 adapter, not a board identifier.
Dry runs are offline. --preflight reads CSI MINFO and, with --nic-stats,
the Windows adapter counters. Only --execute can start a capture.
"""

import argparse
import json
import re
import shutil
import sys
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from csi_lab.hardware.iq_stream import CENTER, RATE, RESERVE
from csi_lab.hardware.iq_stream_bench import LinkDeclined, capture, check_options
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed

from . import iq_stream_nic
from .iq_stream import verify
from .iq_wired import dual_execute, dual_plan, dual_preflight


def _once(local, report, observed, out):
    plan = report["plan"]
    board = local.boards[plan["mac"]]
    port = local.resolve(board)
    until = time.monotonic() + 25
    stream = out / "stream"
    try:
        with closing(local.open(port, speed("S31", "iq"))) as uart:
            result = capture(
                uart,
                observed,
                stream,
                peer=plan["nic_mac"],
                seconds=plan["seconds"],
                order=plan["order"],
                allowed=lambda: time.monotonic() < until,
            )
    except LinkDeclined as exc:
        report["stream"] = {
            "complete": False,
            "started": False,
            "error": str(exc)[:240],
        }
        return
    if not result["evidence"]["stop_confirmed"] or result != verify(stream):
        raise ValueError("停止或长流完整性核验失败，暂不切回 CSI")
    report["stream"] = {
        "sha256": result["sha256"],
        "gaps": result["gaps"],
        "complete": result["complete"],
        "end_known": result["end_known"],
        "terminal": result["evidence"]["terminal"],
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("bindings", type=Path)
    cli.add_argument("--reports", type=Path, default=Path("output/iq-dual-stream"))
    cli.add_argument("--mac", required=True, help="S31 已登记的物理标识")
    cli.add_argument(
        "--nic-mac", required=True, help="本机 .89 直连网卡 MAC，12 位小写十六进制"
    )
    cli.add_argument("--seconds", type=int, required=True, choices=range(1, 11))
    cli.add_argument("--order", choices=["IQ", "QI"], required=True)
    cli.add_argument(
        "--nic-stats",
        action="store_true",
        help="Windows 实测时记录本机直连网卡计数，预检时只检查读数",
    )
    cli.add_argument("--epoch", help="本机 Hub 当前互斥标识")
    cli.add_argument("--out", type=Path, help="新的私有输出目录")
    command = cli.add_mutually_exclusive_group()
    command.add_argument("--preflight", action="store_true", help="仅核对 CSI 启动标识")
    command.add_argument(
        "--execute", metavar="CSI_BOOT", help="显式执行一次有线射频监听"
    )
    args = cli.parse_args(argv)
    if (args.preflight or args.execute is not None) and not (args.epoch or "").strip():
        cli.error("访问设备前必须提供当前 Hub 互斥标识")
    if args.execute is not None and (
        not args.out or not re.fullmatch("[a-f0-9]{16}", args.execute)
    ):
        cli.error("执行需要 CSI 的当前启动标识以及新输出目录")
    pairs = check_options(args.nic_mac, args.seconds, args.order)
    local = LocalModes(
        Enrollment.model_validate_json(args.bindings.read_bytes()).devices
    )
    plan = dual_plan(local, args.mac, args.reports, stream_bench=True)
    plan.update(
        nic_mac=args.nic_mac,
        seconds=args.seconds,
        order=args.order,
        center_hz=CENTER,
        rate_hz=RATE,
        sample_count=pairs,
        profile="s31-esr2-bench",
    )
    print(json.dumps(plan))
    if not args.preflight and args.execute is None:
        return 0
    with PortGuard(args.epoch):
        before = iq_stream_nic.counters(args.nic_mac) if args.nic_stats else None
        if args.preflight:
            print(json.dumps(asdict(dual_preflight(local, plan))))
            return 0
        if (
            args.out.exists()
            or not args.out.parent.is_dir()
            or shutil.disk_usage(args.out.parent).free < pairs * 5 // 2 + RESERVE
        ):
            cli.error("输出父目录不存在、目标已占用或可用空间不足")
        result = dual_execute(local, plan, args.execute, args.out, stream_capture=_once)
        if before is not None and (args.out / "stream/status.json").is_file():
            # Both observations are outside the stream and its critical recovery.
            # Adapter counters include unrelated traffic during this interval.
            try:
                after = iq_stream_nic.counters(args.nic_mac)
                stream = verify(args.out / "stream")
                iq_stream_nic.save(args.out, stream["epoch"], before, after)
            except (OSError, ValueError) as exc:
                print(f"网卡统计未保存，请另核录制和回程状态 · {exc}", file=sys.stderr)
                return 1
    print(args.out / "result.json")
    return 0 if result["success"] and result["stream"]["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
