"""Verify an ESR2 spool offline or explicitly receive from a dedicated S31 Ethernet board.

From CSI_Lab: python -m tools.acceptance.iq_stream --simulate --output-dir output/iq-stream-run
Only --board with --local, --seconds and --order starts a real ESR2 session.
"""

import argparse
import json
from pathlib import Path

from csi_lab.hardware.iq_stream import (
    HEADER,
    PAIRS,
    PAYLOAD,
    RATE,
    LatestPreview,
    StreamArchive,
)
from csi_lab.hardware.iq_stream_net import receive
from csi_lab.hardware.iq_stream_replay import SpoolReader


def readback(directory):
    """Re-scan the original bytes incrementally, checking index ranges and offsets."""
    report = json.loads((directory / "status.json").read_text("utf-8"))
    with (directory / "index.jsonl").open("rb") as index:
        reader = SpoolReader(report, index)
    with (directory / "samples.iq8").open("rb") as raw:
        while chunk := raw.read(1024 * 1024):
            reader.feed(chunk)
    return report, reader.finish()


def verify(directory):
    return readback(directory)[0]


def simulate(directory):
    """Inject one duplicate, one reordered pair and one missing packet."""
    epoch = 7
    count = 2048
    stream = StreamArchive(
        directory, epoch, max_bytes=count * PAYLOAD, order="IQ", preview=LatestPreview()
    )
    for n in [0, 2, 1, 1, *range(4, count)]:
        first = n * PAIRS
        header = HEADER.pack(b"ESR2", 2, 8, epoch, RATE, first, 1234 + first // 20)
        stream.feed(header + bytes((n % 128, 255 - n % 128)) * PAIRS)
    report = stream.finish(expected_end=count * PAIRS, evidence={"simulated": True})
    if (
        report["missing_pairs"] != PAIRS
        or report["duplicates"] != 1
        or report["reordered"] != 1
        or report["complete"]
    ):
        raise AssertionError("ESR2 故障注入统计不符")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--board", help="专用 S31 ESR2 板卡的网口 IPv4")
    parser.add_argument("--local", help="已接线的本机网卡 IPv4")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--order", choices=["IQ", "QI"])
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.board:
        if not (args.local and args.seconds and args.order):
            parser.error("指定 --board 时需要 --local、--seconds 和 --order")
        receive(args.board, args.local, args.output_dir, args.seconds, order=args.order)
    elif args.simulate:
        simulate(args.output_dir)
    report = verify(args.output_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int("error" in report)


if __name__ == "__main__":
    raise SystemExit(main())
