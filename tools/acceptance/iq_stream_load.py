"""Offline S31 ESR2 host load test or read-only counter reconciliation.

--simulate SECONDS uses a paced memory source and a temporary disk spool.
--loopback auto|python drains a prefilled pair of connected 127.0.0.1 sockets.
--audit STREAM verifies a trusted local spool. Optional NIC counters are
independent observations: unicast received, discarded, input errors.
No UART, external destinations, NIC configuration, or hardware probing.
"""

import argparse
import json
import socket
import tempfile
import threading
import time
from pathlib import Path

from csi_lab.hardware.iq_stream import HEADER, PAIRS, PAYLOAD, RATE, TERMINAL_STATUSES
from csi_lab.hardware.iq_stream_bench import (
    SOCKET_BUFFER,
    _BoundedStream,
    _receive_timeout,
)
from csi_lab.hardware.iq_stream_net import _Pipeline
from csi_lab.hardware.iq_stream_replay import host_statistics as _host

from .iq_stream import readback


def _require(value):
    if not value:
        raise ValueError("ESR2 回执、主机计数或网卡差值无效")


def _count(value):
    _require(type(value) is int and 0 <= value < 2**64)
    return value


def _board(evidence, summary):
    if "terminal" not in evidence:
        return None
    terminal = evidence["terminal"]
    sent = _count(terminal["sent"])
    produced = _count(terminal["produced"])
    status = terminal["status"]
    _require(
        status in TERMINAL_STATUSES
        and summary.get("stop_confirmed") is True
        and summary["recorded_pairs"] <= sent * PAIRS <= produced
        and produced % PAIRS == 0
        and summary["recorded_pairs"] + summary["missing_pairs"] <= produced
        and summary["end_known"] == (status == "OK")
    )
    if status == "OK":
        _require(
            sent * PAIRS
            == produced
            == summary["recorded_pairs"] + summary["missing_pairs"]
        )
    return {"status": status, "sent": sent, "produced": produced}


def audit(directory, *, nic_before=None, nic_after=None):
    """Report verified intervals. Do not infer missing tails, causes or NIC identity."""
    report, src = readback(Path(directory))
    evidence = report["evidence"]
    host = _host(evidence.get("host"), src)
    board = _board(evidence, src)
    stored = src["recorded_pairs"] // PAIRS
    missing = src["missing_pairs"]
    gaps = [
        {
            "first_pair": start,
            "end_pair": stop,
            "first_us": start / (RATE // 1_000_000),
            "duration_us": (stop - start) / (RATE // 1_000_000),
            "packets": (stop - start) // PAIRS
            if start % PAIRS == stop % PAIRS == 0
            else None,
        }
        for start, stop in src["gap_ranges"]
    ]
    nic = None
    if nic_before is not None or nic_after is not None:
        _require(
            not src["simulated"] and nic_before is not None and nic_after is not None
        )
        _require(len(nic_before) == len(nic_after) == 3)
        unicast, discarded, errors = [
            _count(_count(b) - _count(a))
            for a, b in zip(nic_before, nic_after, strict=True)
        ]
        received = host.get("received_packets") if host else None
        nic = {
            "unicast": unicast,
            "discarded": discarded,
            "errors": errors,
            "sent_minus_unicast_and_discarded": board["sent"] - unicast - discarded
            if board
            else None,
            "unicast_minus_received": unicast - received
            if received is not None
            else None,
            "unicast_minus_stored": unicast - stored,
            "discarded_minus_missing": discarded - missing // PAIRS
            if (src["end_known"] and board and missing % PAIRS == 0)
            else None,
        }
    return {
        "scope": "offline-esr2-counter-review",
        "limits": "计数差仅供同一专用网口同一轮次对照，不能定位丢包原因。未知尾部不计入缺口。模拟和回环均不经过实体网卡。",
        **{
            key: src[key]
            for key in (
                "simulated",
                "complete",
                "failed",
                "start_known",
                "end_known",
                "missing_pairs",
                "recorded_pairs",
                "gaps",
                "late",
                "duplicates",
                "reordered",
                "malformed",
                "other_epoch",
            )
        },
        "stored_packets": stored,
        "gap_details": gaps,
        "omitted_gaps": src["gaps"] - len(gaps),
        "board": board,
        "host": host,
        "nic": nic,
    }


class _Source:
    """Generate ESR2 datagrams in bursts of 64. Never open a socket."""

    def __init__(self, count, speed):
        self.count = count
        self.speed = speed
        self.position = 0
        self.start = None
        self.done = threading.Event()

    def recv(self, size):
        if self.position >= self.count:
            self.done.set()
            time.sleep(0.002)
            raise TimeoutError
        first = self.position * PAIRS
        if self.start is None:
            self.start = time.monotonic_ns()
        if self.position % 64 == 0:
            wait = (
                self.start
                + first * 1_000_000_000 // (RATE * self.speed)
                - time.monotonic_ns()
            )
            if wait > 0:
                time.sleep(wait / 1_000_000_000)
        self.position += 1
        header = HEADER.pack(b"ESR2", 2, 8, 7, RATE, first, first // 20)
        return header + bytes([self.position % 251]) * PAYLOAD


def _exercise(source, sock, *, wait=None):
    """Exercise the real queue, guarded writer, fsync and full readback."""
    packets = source.count
    with tempfile.TemporaryDirectory(prefix="iq-esr2-load-") as tmp:
        folder = Path(tmp) / "stream"
        archive = _BoundedStream(folder, 7, order="IQ", max_bytes=packets * PAYLOAD)
        pipe = _Pipeline(
            sock,
            None,
            archive,
            connected=True,
            requested_buffer=SOCKET_BUFFER if wait else None,
        )
        if wait:
            pipe.stats["receive_wait"] = wait
        start = time.monotonic_ns()
        try:
            pipe.writer.start()
            pipe.receiver.start()
            if not wait:
                until = time.monotonic() + packets * PAIRS / RATE + 5
                while not pipe.fault.is_set() and not source.done.wait(0.02):
                    if time.monotonic() > until:
                        pipe.errors["control"] = "模拟源超时"
                        break
            pipe.drain(3)
        finally:
            pipe.close()
            archive.finish(
                # Only emitted packets have an independently known end. If
                # backpressure stopped generation, never count the rest as lost.
                expected_end=source.position * PAIRS,
                error=" / ".join(pipe.errors.values()),
                evidence={"host": pipe.stats, "simulated": True, "faults": pipe.errors},
            )
        elapsed = time.monotonic_ns() - start
        result = audit(folder)
        result["load"] = {
            "mode": "loopback_prefilled" if wait else "synthetic_paced",
            "requested_speed": None if wait else source.speed,
            "target_MB_s": None if wait else 40 * source.speed,
            "target_packets": packets,
            "emitted_packets": source.position,
            "not_emitted_packets": packets - source.position,
            "elapsed_to_fsync_us": elapsed // 1000,
            "MB_s_including_finalize": round(
                result["recorded_pairs"] * 2000 / elapsed, 3
            )
            if elapsed
            else None,
        }
        return result


def simulate(seconds, *, speed=1):
    _require(
        type(seconds) is int
        and 1 <= seconds <= 10
        and type(speed) is int
        and speed in (1, 2, 4)
    )
    source = _Source(RATE * seconds // PAIRS, speed)
    return _exercise(source, source)


def loopback(mode):
    """Separate receiver throughput from the Python sender and its scheduling."""
    _require(mode in ("python", "auto"))
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx,
    ):
        rx.bind(("127.0.0.1", 0))
        tx.bind(("127.0.0.1", 0))
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER)
        rx.connect(tx.getsockname())
        tx.connect(rx.getsockname())
        tx.settimeout(0.25)
        if mode == "auto":
            wait = _receive_timeout(rx)
        else:
            wait = "python_timeout"
            rx.settimeout(0.05)
        source = _Source(15_040, 1)
        while source.position < source.count:
            data = source.recv(2048)
            _require(tx.send(data) == len(data))
        return _exercise(source, rx, wait=wait)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", type=int, choices=range(1, 11), metavar="SECONDS")
    mode.add_argument("--loopback", choices=("auto", "python"))
    mode.add_argument("--audit", type=Path, metavar="STREAM")
    parser.add_argument("--speed", type=int, choices=(1, 2, 4))
    for name in ("before", "after"):
        parser.add_argument(
            "--nic-" + name,
            type=int,
            nargs=3,
            metavar=("UNICAST", "DISCARDS", "ERRORS"),
        )
    args = parser.parse_args(argv)
    try:
        if args.loopback:
            _require(args.nic_before is args.nic_after is args.speed is None)
            result = loopback(args.loopback)
        elif args.simulate:
            _require(args.nic_before is args.nic_after is None)
            result = simulate(args.simulate, speed=args.speed or 1)
        else:
            _require(args.speed is None)
            result = audit(
                args.audit, nic_before=args.nic_before, nic_after=args.nic_after
            )
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        RuntimeError,
        OverflowError,
    ):
        parser.error("请核对本机 ESR2 原件、可用空间和本轮网卡起止计数")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return int(not args.audit and not result["complete"])


if __name__ == "__main__":
    raise SystemExit(main())
