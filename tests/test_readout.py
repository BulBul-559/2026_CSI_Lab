"""RANGE recovery, bounded retries and frozen snapshot invariants."""

import zlib
from collections import Counter

import pytest

from csi_lab.hardware.protocol import HEAD
from csi_lab.hardware.transport import unpack_frame
from csi_lab.readout import (
    CHECK,
    HEADER,
    QUERY,
    Reader,
    exchange,
    query_cache,
    transfer_stats,
)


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
        assert cmd == "READ3"
        ver = 3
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


def read(board, size=16):
    stats = transfer_stats()
    reader = Reader(None, 123, stats, lambda: True, size, board)
    return reader.stream({"A": (0, 41), "B": (1, 32)}, {"A": 1228, "B": 1228}), stats


@pytest.mark.parametrize("window", [1, 2, 4, 8, 16])
def test_fixed_frames(window):
    board = Board()
    stream, stats = read(board, window)
    output = {"A": [], "B": []}
    for lane, row in stream:
        output[lane].append(row)
    for peer, (r, count) in enumerate([("A", 41), ("B", 32)]):
        assert output[r] == [unpack_frame(frame(peer, i), 123) for i in range(count)]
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
    assert board.requests[3] == (0, 2, 0b11111)
    assert stats["min_window"] < 16 and stats["shrinks"] >= 1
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


def test_read_only_metadata_and_freeze_are_distinct():
    board = Board()
    assert query_cache(None, 0, 123, rpc=board) == {"count": 41, "capacity": 1228}
    assert board.requests == [(0, QUERY, 0)]
    list(read(board)[0])
    assert board.requests[1:3] == [(0, 41, 0), (1, 32, 0)]


def test_outage_splits_bitmap_and_does_not_reread_received_indices():
    board = Board()

    def scatter(*args):
        for packet in board(*args):
            _, _, peer, _, _, _, _, start, index, *_ = HEADER.unpack_from(packet)
            if (
                peer == 0
                and start == 0
                and index in (0, 3, 15)
                and board.calls[peer, index] == 1
            ):
                continue
            yield packet

    stream, stats = read(scatter)
    assert len(list(stream)) == 73
    assert board.requests[3:5] == [(0, 0, 9), (0, 15, 1)]
    assert stats["retries"] == 3 and stats["min_window"] == 8
    assert board.calls[0, 9] == 1


def test_cancel_during_reply_does_not_emit_or_retry():
    board = Board()
    stats = transfer_stats()
    reader = Reader(None, 123, stats, lambda: len(board.requests) < 2, rpc=board)
    with pytest.raises(TimeoutError, match="回传中断"):
        next(reader.stream({"A": (0, 41)}, {"A": 1228}))
    assert len(board.requests) == 2 and stats["frames"] == 0


def test_no_metadata_no_data_reads():
    calls = []
    with pytest.raises(TimeoutError, match="RANGE"):
        query_cache(None, 1, 123, rpc=lambda _, line, *args: calls.append(line) or ())
    assert len(calls) == 3 and all(x.endswith(" 65535 0") for x in calls)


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
