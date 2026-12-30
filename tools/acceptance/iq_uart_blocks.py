"""Optional S31 IQB1 archive bench. No board access without --preflight or --execute."""

import argparse
import json
import re
import shutil
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from csi_lab.hardware.iq_uart_blocks import (
    BLOCK,
    CENTER,
    PAIRS,
    PROFILES,
    RATE,
    SHORT_PAIRS,
    block_count,
    capture,
)
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_capture_blocks import bench_reset
from csi_lab.iq_local import Enrollment, LocalModes, speed

from .iq_wired import dual_execute, dual_plan, dual_preflight


def _once(local, report, observed, out):
    board = local.boards[observed.mac]
    port = local.resolve(board)
    evidence = report["capture"] = {}
    deadline = time.monotonic() + 170
    with closing(local.open(port, speed("S31", "iq"))) as uart:
        capture(
            uart,
            observed,
            out / "capture.iq8",
            allowed=lambda: time.monotonic() < deadline,
            evidence=evidence,
            pairs=report["plan"]["sample_count"],
            legacy_abandon=not report["plan"].get("short_blocks"),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("--reports", type=Path)
    parser.add_argument("--pairs", type=int, choices=tuple(PROFILES), default=PAIRS)
    parser.add_argument("--mac", required=True)
    parser.add_argument("--order", required=True, choices=["IQ", "QI"])
    parser.add_argument("--epoch", help="当前 Hub 串口互斥标识")
    parser.add_argument("--out", type=Path, help="新建单次实验目录")
    command = parser.add_mutually_exclusive_group()
    command.add_argument(
        "--preflight", action="store_true", help="仅读取当前 CSI 的 MINFO"
    )
    command.add_argument(
        "--execute", metavar="CSI_BOOT", help="确认一次指定长度的接收和分块读回"
    )
    args = parser.parse_args(argv)
    if (args.preflight or args.execute is not None) and not (args.epoch or "").strip():
        parser.error("访问设备必须提供当前 Hub 的 --epoch")
    if args.execute is not None and (
        not args.out or not re.fullmatch("[a-f0-9]{16}", args.execute)
    ):
        parser.error("执行需要当前 CSI 启动标识和新输出目录")
    local = LocalModes(
        Enrollment.model_validate_json(args.bindings.read_bytes()).devices
    )
    reports = args.reports or Path(
        "output/iq-dual-s31-blocks"
        if args.pairs == SHORT_PAIRS
        else "output/iq-dual-blocks"
    )
    plan = dual_plan(local, args.mac, reports, blocks_bench=True)
    plan.update(
        profile=PROFILES[args.pairs],
        order=args.order,
        rate_hz=RATE,
        center_hz=CENTER,
        sample_count=args.pairs,
        block_size=BLOCK,
        block_count=block_count(args.pairs),
    )
    if bench_reset(plan) != local.boards[args.mac].iq_reset:
        parser.error("IQB1 台架镜像与登记复位方式不符")
    print(json.dumps(plan))
    if not args.preflight and args.execute is None:
        return 0
    with PortGuard(args.epoch):
        if args.preflight:
            print(json.dumps(asdict(dual_preflight(local, plan))))
            return 0
        if (
            args.out.exists()
            or not args.out.parent.is_dir()
            or shutil.disk_usage(args.out.parent).free < 4 * args.pairs
        ):
            parser.error("输出目录已占用、上级目录不存在或可用空间不足")
        result = dual_execute(local, plan, args.execute, args.out, blocks_capture=_once)
    print(args.out / "result.json")
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
