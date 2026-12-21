"""Replay the same indexed CSI on old, wrapped and batched paths."""

import zlib
from collections import Counter

import pytest

from csi_lab.readout import CHECK, HEADER, QUERY, Reader, exchange, negotiate
from modes import HEAD
from transport import unpack_frame


def checksum(data):
    return data + CHECK.pack(zlib.crc32(data))


def frame(peer, index):
    seq = 10 + index + peer * 2
    return checksum(
        HEAD.pack(b"C5IQ", 123, seq, 1000 * seq, 0, 490, 4, 11, 0, 0, -35)
        + bytes([166])
        + bytes((i + index) % 256 for i in range(490))
    )


class Board:
    def __init__(self, fail=None):
        self.calls = Counter()
        self.requests = []
        self.fail = fail

    def __call__(self, port, line, until, alive):
        cmd, p, g, req, first, mask = line.split()
        ver = int(cmd[-1])
        p, g, req, first, mask = map(int, [p, g, req, first, mask])
        self.requests.append((p, first, mask))
        total = [41, 32][p]
        wanted = [first + i for i in range(16) if mask & (1 << i)] if mask else [QUERY]
        for i in reversed(wanted):
            self.calls[p, i] += 1
            data = frame(p, i) if mask else b""
            if self.fail == "retry" and mask and self.calls[p, i] == 1:
                if i in [2, 3, 4]:
                    continue
                if i == 6:
                    data = data[:-1] + bytes([data[-1] ^ 1])
            if self.fail == "missing" and i == 7:
                continue
            changed = int(self.fail == "total" and mask != 0)
            epoch = 0 if self.fail == "boot" and mask else g
            raw = checksum(
                HEADER.pack(
                    b"CSB2",
                    ver,
                    p,
                    int(not mask),
                    int(bool(mask)),
                    epoch,
                    req,
                    first,
                    i,
                    total + changed,
                    1228,
                    len(data),
                )
                + data
            )
            if self.fail == "retry" and i == 5 and self.calls[p, i] == 1:
                raw = raw[:-1] + bytes([raw[-1] ^ 1])
            yield raw
            if self.fail == "retry" and i == 9:
                yield raw


def read(board, version=3, size=16):
    stats = dict.fromkeys(
        [
            "requests",
            "retries",
            "reply_bytes",
            "decode_ns",
            "frames",
            "request_ns",
            "slowest_ns",
        ],
        0,
    )
    reader = Reader(None, 123, version, stats, lambda: True, size, board)
    return reader.stream({"A": (0, 41), "B": (1, 32)}, {"A": 1228, "B": 1228}), stats


@pytest.mark.parametrize("ver,window", [(2, 1), *((3, k) for k in (1, 2, 4, 8, 16))])
def test_fixed_frames(ver, window):
    board = Board()
    stream, stats = read(board, ver, window)
    output = {"A": [], "B": []}
    for lane, row in stream:
        output[lane].append(row)
    for peer, (r, count) in enumerate([("A", 41), ("B", 32)]):
        assert output[r] == [
            unpack_frame(bytes.fromhex(frame(peer, i).hex()), 123) for i in range(count)
        ]
        assert stats["lanes"][r]["prefix"] == count
    assert stats["frames"] == 73 and not stats["retries"]
    assert [r[0] for r in board.requests[:6]] == [0, 1, 0, 1, 0, 1]


def test_holes_reorder_corrupt_and_duplicates():
    board = Board("retry")
    stream, stats = read(board)
    rows = list(stream)
    assert len(rows) == stats["frames"] == 73
    assert [r[0] for lane, r in rows if lane == "A"] == list(range(10, 51))
    assert stats["bad_replies"] == 4 and stats["duplicates"] == 2
    assert stats["retries"] == 10
    assert board.requests[3] == (0, 0, 0b1111100)
    assert board.calls[0, 0] == 1 and board.calls[0, 4] == 2


def test_error_limit_only_contiguous_prefix():
    board = Board("missing")
    stream, stats = read(board)
    prefix = []
    with pytest.raises(TimeoutError, match="7"):
        for _, row in stream:
            prefix.append(row[0])
    assert prefix == list(range(10, 17))
    assert board.calls[0, 7] == 4 and board.calls[0, 8] == 1
    assert stats["lanes"]["A"]["missing"] == [7]


@pytest.mark.parametrize("fault", ["boot", "total"])
def test_mismatched_snapshot(fault):
    with pytest.raises(RuntimeError, match="冻结"):
        list(read(Board(fault))[0])


def test_negotiation():
    old = {"protocols": [1]}
    new = {"protocols": [1, 2, 3]}
    assert negotiate(new, [new, new]) == 3
    assert negotiate(new, [new, old]) == 2
    assert negotiate(new, [new, None]) == 1
    assert negotiate(old, [new]) == 1
    assert negotiate(new, [new], 1) == 1


def test_uart_resume_after_incomplete_frame():
    class Port:
        data = bytearray(b"log line\n\x00\x05a\x00\x00\x03hi\x02z\x00")
        in_waiting = 3

        def read(self, size):
            b = self.data[:size]
            del self.data[:size]
            return b

        def write(self, b):
            assert b == b"\nREAD3\n"

    port = Port()
    assert list(exchange(port, "READ3", float("inf"), lambda: bool(port.data))) == [
        b"hi\x00z"
    ]


def test_live_progress_uses_verified_counts_and_ignores_bad_telemetry():
    from csi_lab.tracing import metrics

    state = {
        "protocol": "RANGE",
        "lanes": {
            "A": {"verified": 70, "total": 121, "retries": 2},
            "B": {"verified": 50, "total": 119, "retries": 4},
        },
        "frozen_ns": 100_000_000,
        "elapsed_ns": 1_100_000_000,
    }
    items = [{"role": "A"}, {"role": "B"}]
    live = metrics(state, items)
    assert (live["verified"], live["total"], live["fps"], live["eta_seconds"]) == (
        120,
        240,
        120,
        1,
    )
    assert live["lanes"]["A"]["fps"] == 70
    state["elapsed_ns"] = 100_000_000
    assert metrics(state, items)["eta_seconds"] is None
    state["lanes"]["A"]["verified"] = 125
    assert metrics(state, items) is None
    assert metrics(None, items) is None
