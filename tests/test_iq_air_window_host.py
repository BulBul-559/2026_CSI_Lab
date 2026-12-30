"""Serial framing and selective recovery across a complete C5 radio download."""

import hashlib
import json
import struct
import zlib

import pytest
from test_iq_air_read import _session


class Windows:
    def __init__(self, fault):
        self.fault = fault
        self.sent = []
        self.waiting = bytearray()

    def read(self, size):
        # Deliberately short serial reads, including a split frame header.
        count = min(53, size)
        part = bytes(self.waiting[:count])
        del self.waiting[:count]
        return part

    def reply(self, cmd, board):
        assert not self.waiting
        v, b, r, c, tag, first, mask = cmd.split()
        assert (v, b, r, c) == ("IHWINDOW", board.boot, "1", board.crc)
        first, mask = int(first), int(mask, 16)
        assert first % 16 == 0 and mask and (first != 2240 or mask < 16)
        self.sent.append((first, mask))
        i = len(self.sent)
        received = mask
        if self.fault == "repair" and i == 1:
            received &= ~0x8001
        if self.fault == "loss" and i <= 3 or self.fault == "exhaust":
            received = 0
        if self.fault == "last" and first == 2240 and mask == 15:
            received &= ~8
        for bit in range(16):
            if received & (1 << bit):
                number = first + bit
                offset = number * 160
                data = board.raw[offset : offset + 160]
                header = struct.pack(
                    "<4s16sIII", b"IQB1", bytes.fromhex(tag), number, offset, len(data)
                )
                if self.fault == "conflict" and number == 1:
                    data = bytes(160)
                frame = header + struct.pack("<I", zlib.crc32(header + data)) + data
                if self.fault == "repair" and i == 1 and number == 4:
                    frame = frame[:-1] + bytes([frame[-1] ^ 1])
                self.waiting += frame
        length = len(self.waiting)
        status = "OK" if received == mask else "GAPS"
        if self.fault == "order":
            self.waiting[20] = 1
        if self.fault == "short":
            self.waiting.pop()
        if self.fault == "size":
            length += 1
        if self.fault == "old":
            tag = "f" * 32
        if self.fault == "stale":
            first += 16
        if self.fault == "shift":
            mask = 1
        if self.fault == "noend" and first == 2240:
            status = "NOEND"
        if self.fault == "invalid":
            status = "GAPS"
        if self.fault == "outside" and first == 2240:
            received = 31
        if self.fault == "magic":
            self.waiting[0] = 0
        return f"@IHWINDOW 1 {tag} {first} {mask:04x} {received:04x} {length} {status}"


@pytest.mark.parametrize("fault", ["", "repair", "loss", "last"])
def test_assemble_then_match_and_store_before_release(tmp_path, fault):
    port = Windows(fault)
    board, state, report, finish = _session(tmp_path, window=port)
    finish()
    assert not board.held and not state.connected
    r = report["air_result"]
    assert r["verified"] and r["closed"] and r["full_transfer"]
    assert r["total_blocks"] == 2244 and r["confirmed_bytes"] == 358912
    timings = r["host_timing_us"]
    assert timings["request_to_header"] > 0 and timings["body_read"] > 0
    assert sum(timings.values()) <= round(r["duration_ms"] * 1000) + 1
    if fault != "repair":
        assert not r["crc_errors"]
    assert r["sha256"] == hashlib.sha256(board.raw).hexdigest()
    assert (tmp_path / r["file"]).read_bytes() == board.raw
    assert (
        json.loads((tmp_path / "before-release.json").read_bytes())["air_result"] == r
    )
    if not fault:
        assert len(port.sent) == 141 and port.sent[-1] == (2240, 0xF)
    if fault == "repair":
        assert port.sent[:3] == [(0, 65535), (0, 0x8011), (16, 65535)]
        assert r["damaged_blocks"] == 1 and r["repair_blocks"] == 3
        (error,) = r["crc_errors"]
        assert (error["request"], error["index"]) == (0, 4)
        assert error["computed"] != error["reported"]
    if fault == "loss":
        assert port.sent[:7] == [
            (0, 65535),
            (0, 255),
            (0, 65280),
            (0, 15),
            (0, 240),
            (0, 3840),
            (0, 61440),
        ]
    if fault == "last":
        assert port.sent[-1] == (2240, 8) and r["repair_blocks"] == 1


@pytest.mark.parametrize(
    "fault",
    [
        "exhaust",
        "noend",
        "old",
        "stale",
        "size",
        "shift",
        "order",
        "conflict",
        "magic",
        "outside",
        "short",
        "invalid",
    ],
)
def test_invalid_window_never_releases_or_credits_partial(tmp_path, fault):
    port = Windows(fault)
    board, state, report, finish = _session(tmp_path, window=port)
    finish()
    assert report["error"] == "AIR_CHECK_UNCONFIRMED"
    r = report["air_result"]
    assert r["closed"] and not r["verified"] and not r["full_transfer"]
    assert board.held and not state.connected and "IHFREE" not in board.calls
    assert not (tmp_path / "wireless.iq8").exists()
    assert (tmp_path / (board.mac + ".iq8")).read_bytes() == board.raw
    if fault == "exhaust":
        assert len(port.sent) == 1 + 2 + 4 + 16
        assert sum(mask.bit_count() for _, mask in port.sent) == 16 * 4
    if fault == "noend":
        assert r["confirmed_bytes"] == len(board.raw) and not r["verified"]
