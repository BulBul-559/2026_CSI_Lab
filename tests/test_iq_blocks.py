"""Transport-independent snapshot cache. No active radio link or CSI framing."""

import threading
import zlib
from dataclasses import replace

import pytest

from csi_lab.hardware.iq_blocks import (
    HEADER,
    BlockAssembler,
    CorruptedBlock,
    Segment,
    SnapshotCache,
    encode,
    payload_limit,
)

RAW = bytes(range(256)) * 4
SEG = Segment(
    "session", "run", "r", "item", "segment", "board", "boot", 1, len(RAW), 214
)


def held():
    cache = SnapshotCache("board", "boot")
    end = cache.hold(SEG, RAW)
    return cache, end, BlockAssembler(SEG)


def test_wire_budget_includes_header_and_outer_overhead():
    assert HEADER.size == 36
    assert payload_limit(250, 1470) == 214
    assert payload_limit(1470, 1470) == 1434
    assert payload_limit(250, 250, envelope=17) == 196
    assert payload_limit(2**24, 2**24) == 1024 * 1024
    with pytest.raises(ValueError):
        payload_limit(50, 50, envelope=13)


def test_out_of_order_resend_and_conflict():
    cache, end, rx = held()
    frames = cache.read(SEG, rx.missing())
    assert len(frames[0]) == 250 and len(frames[-1]) == 204
    assert rx.accept(frames[1]) == rx.accept(frames[1]) == 0
    assert rx.accept(frames[0]) == 428 and rx.duplicates == 1
    with pytest.raises(ValueError, match="冲突"):
        rx.accept(encode(SEG, 0, b"1" * 214))
    for frame in frames[2:]:
        rx.accept(frame)
    assert rx.verified(end) == RAW
    with pytest.raises(ValueError, match="收尾"):
        rx.verified(replace(end, crc32=0))


@pytest.mark.parametrize(
    "change",
    [
        {"session": "other"},
        {"run": "other"},
        {"round_id": "new"},
        {"device": "other"},
        {"boot": "reset"},
        {"item": "other"},
        {"segment": "other"},
        {"generation": 2},
    ],
)
def test_reject_wrong_binding(change):
    cache, end, rx = held()
    stale = replace(SEG, **change)
    with pytest.raises(ValueError):
        rx.accept(encode(stale, 0, RAW[:214]))
    with pytest.raises(ValueError):
        cache.read(stale, (0,))
    with pytest.raises(ValueError, match="缺块"):
        rx.verified(end)


def test_damage_and_bounds():
    cache, _, rx = held()
    frame = cache.read(SEG, (0,))[0]
    with pytest.raises(CorruptedBlock):
        rx.accept(frame[:-1] + b"\x00")
    for bad in (
        frame[:-1],
        frame + b"\0",
        b"RANGE 3",
        HEADER.pack(b"IQB1", SEG.tag, 0, 1, 214, 0) + RAW[:214],
    ):
        with pytest.raises(ValueError):
            rx.accept(bad)
    assert rx.confirmed == 0
    for offset in (-1, 1, 100, len(RAW)):
        with pytest.raises(ValueError):
            cache.read(SEG, (offset,))


def test_retry_only_missing_then_confirm_durable_copy(tmp_path):
    cache, end, rx = held()
    requests = []

    def link(offsets):
        requests.append(offsets)
        frames = cache.read(SEG, offsets)
        if len(requests) == 1:
            return [frames[1], frames[0][:-1] + b"\0", frames[3]]
        return frames

    rx.pull(link, window=4)
    assert requests == [(0, 214, 428, 642), (0, 428), (856,)] and rx.damaged == 1
    assert cache.hold(SEG, RAW) == end and end.crc32 == zlib.crc32(RAW)
    with pytest.raises(RuntimeError):
        cache.hold(replace(SEG, generation=2), RAW)
    path = tmp_path / "segment.iq8"
    saved = rx.save(path, end)
    assert path.read_bytes() == RAW
    with pytest.raises(ValueError, match="缓存"):
        cache.release(replace(saved, sha256="0" * 64))
    assert cache.read(SEG, (0,))
    cache.release(saved)
    cache.release(saved)
    with pytest.raises(ValueError):
        cache.read(SEG, (0,))
    with pytest.raises(ValueError):
        cache.hold(SEG, RAW)
    second = replace(SEG, generation=2)
    cache.hold(second, RAW)
    cache.release(saved)
    assert cache.read(second, (0,))


def test_interrupt_keeps_same_board_snapshot():
    cache, end, rx = held()
    rx.accept(cache.read(SEG, (0,))[0])
    calls = []
    with pytest.raises(TimeoutError):
        rx.pull(lambda offsets: calls.append(offsets) or [], window=4, retries=2)
    assert [len(x) for x in calls] == [4, 2, 1]
    assert rx.confirmed == 214
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(InterruptedError):
        rx.pull(lambda _: [], cancel=cancelled)
    rx.pull(lambda offsets: cache.read(SEG, offsets))
    assert rx.verified(end) == RAW
