"""No hardware. Synthetic flash catches sector-boundary and identity errors."""

import struct
from types import SimpleNamespace

import pytest

from tools.acceptance import iq_install as installer

TABLE = b"\x01" * 4096
FAKE = [
    (0x210000, b"iq"),
    (0x410000, installer.initial_ota()),
    (0x10000, b"csi"),
    (0x2000, b"loader"),
    (0x8000, b"new"),
]


class Memory:
    def __init__(self):
        self.data = bytearray(b"\xff" * 0x1000000)
        self.data[0x8000:0x9000] = TABLE
        self.data[0x9000:0x10000] = b"x" * 0x7000
        self.writes = []
        self.corrupt = False

    def read_flash(self, esp, at, length, **kw):
        return self.data[at : at + length]

    def erase_region(self, esp, at, length):
        self.writes.append((at, length))
        self.data[at : at + length] = b"\xff" * length

    def write_flash(self, esp, data, **kw):
        for at, raw in data:
            self.writes.append((at, len(raw)))
            self.data[at : at + len(raw)] = raw
            if self.corrupt:
                self.data[at] ^= 1


@pytest.mark.parametrize("mismatch", [None, 0x2000, 0x8000, 0x10000])
def test_inactive_slot_only(monkeypatch, mismatch):
    tool = Memory()
    chunks = list(FAKE)
    chunks[2] = (0x10000, b"c" * 400)
    chunks[4] = (0x8000, b"t" * 3072)
    monkeypatch.setattr(installer.dual, "TABLE_SHA256", installer.digest(chunks[4][1]))
    for address, data in chunks[2:]:
        tool.data[address : address + len(data)] = data
    tool.data[0x8C00:0x9000] = b"\xff" * 1024
    tool.data[0x412000] = 5
    if mismatch:
        tool.data[mismatch] ^= 1
        with pytest.raises(ValueError):
            installer.program(tool, None, "c5", chunks, False, iq_only=True)
        assert not tool.writes
        return
    installer.program(tool, None, "c5", chunks, False, iq_only=True)
    assert tool.writes == [(0x210000, 2)] and tool.data[0x412000] == 5


def test_initial_selection():
    region = installer.initial_ota()
    assert len(region) == 8192
    assert struct.unpack("<I20sII", region[:32]) == (1, b"\xff" * 20, 2, 0x4743989A)
    assert region[32:] == b"\xff" * (8192 - 32)


@pytest.mark.parametrize(
    "case", ["mac", "chip", "secure", "encrypted", "size", "matching"]
)
def test_identity(case):
    rom = SimpleNamespace(
        CHIP_NAME="ESP32-S31" if case == "chip" else "ESP32-C5",
        read_mac=lambda: bytes.fromhex("001122334455"),
        get_secure_boot_enabled=lambda: case == "secure",
        get_flash_encryption_enabled=lambda: case == "encrypted",
    )

    def verify():
        installer.verify_identity(
            "c5",
            "001122334455" if case != "mac" else "deadbeef0102",
            rom,
            "16MB" if case == "size" else "32MB",
        )

    if case == "matching":
        verify()
    else:
        with pytest.raises(ValueError):
            verify()


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_precise_write_scope(monkeypatch, target):
    tool = Memory()
    monkeypatch.setitem(installer.OLD, target, installer.digest(TABLE))
    monkeypatch.setattr(
        installer,
        "partitions",
        lambda data: [{"label": "model", "offset": "0x200000", "size": "0xe00000"}],
    )
    if target == "s31":
        tool.data[0xFFFFFF] = 5
    installer.program(tool, None, target, FAKE, target == "s31")
    assert tool.data[0x9000:0x10000] == b"x" * 0x7000
    assert tool.writes[0] == (installer.MODEL if target == "s31" else installer.CONTROL)
    assert [at for at, _ in tool.writes[1:]] == [at for at, _ in FAKE]
    assert tool.data[0xFFFFFF] == 255


@pytest.mark.parametrize(
    "case",
    [
        "table",
        "occupied",
        "extra",
        "wrong_model",
        "no_consent",
        "moved",
        "large",
        "readback",
    ],
)
def test_fail_closed(monkeypatch, case):
    tool = Memory()
    target = "s31" if case in ("wrong_model", "no_consent") else "c5"
    if case != "table":
        monkeypatch.setitem(installer.OLD, target, installer.digest(TABLE))
    monkeypatch.setattr(
        installer,
        "partitions",
        lambda data: [{"label": "model", "offset": "0x300000", "size": "0xd00000"}],
    )
    chunks = list(FAKE)
    if case == "occupied":
        tool.data[0x412000] = 1
    if case == "moved":
        chunks[-1] = (0x9000, b"table")
    if case == "large":
        chunks[-1] = (0x8000, b"t" * 4097)
    tool.corrupt = case == "readback"
    with pytest.raises((RuntimeError, ValueError)):
        installer.program(tool, None, target, chunks, case in ("extra", "wrong_model"))
    if tool.corrupt:
        assert len(tool.writes) == 2
        assert tool.data[0x8000:0x9000] == TABLE
    else:
        assert not tool.writes
