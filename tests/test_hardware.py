"""Hardware boundary checks. All ports and packets are local fakes."""

import struct
import zlib
from unittest.mock import Mock

import pytest

from csi_lab.hardware import protocol, serial_io, transport


def test_explicit_serial_only(monkeypatch):
    fake = Mock(spec=["open", "close", "reset_input_buffer", "read", "write"])
    serial = Mock(return_value=fake)
    monkeypatch.setattr(serial_io.serial, "Serial", serial)
    lab = protocol.Lab()
    with pytest.raises(ValueError, match="未连接"):
        lab.cmd(0, "INFO")
    serial.assert_not_called()
    fake.open.side_effect = lambda: assert_port(fake)
    lab.ports[0] = serial_io.open_port("virtual", 4000000)
    fake.in_waiting = 32
    fake.read.return_value = b"@LAB 0 1 2 3 4 5 6 7 8\n"
    assert lab.cmd(0, "INFO") == list(range(9))
    fake.write.assert_called_once_with(b"\nINFO\n")
    lab.close()
    fake.close.assert_called_once()


def assert_port(port):
    assert port.port == "virtual" and port.dtr is False and port.rts is False


def test_optional_ethernet_key(tmp_path, monkeypatch):
    path = tmp_path / "dummy.h"
    socket = Mock()
    monkeypatch.setattr(transport.socket, "socket", socket)
    with pytest.raises(FileNotFoundError):
        transport.Ethernet(path)
    path.write_bytes(b"broken")
    with pytest.raises(ValueError, match="无效"):
        transport.Ethernet(path)
    socket.assert_not_called()
    path.write_bytes(b'"' + b"0" * 32 + b'"')
    monkeypatch.setattr(transport.secrets, "token_hex", lambda size: "12345678")
    sock = socket.return_value
    sock.recv.side_effect = [b"old", b"12345678@LAB 2 1 2 3 4 5 6 7 8\n"]
    lab = protocol.Lab()
    lab.ports[2] = transport.Ethernet(path)
    assert lab.cmd(2, "INFO") == [2, *range(1, 9)]
    sock.send.assert_called_once_with(b"0" * 32 + b" 12345678 INFO")
    lab.close()
    sock.close.assert_called_once()


@pytest.mark.parametrize("prefix,noise", [(b"C5IQ", b"\xa6"), (b"C4IQ", b"")])
def test_incomplete_frame_resync(prefix, noise):
    lab = protocol.Lab()
    lab.gen = 7
    lab.crc[0] = 0
    lab.buf[0] = bytearray()
    port = lab.ports[0] = Mock()
    iq = b"\xff\x02\x03\xfc"
    raw = (
        struct.pack("<4sIIIIHBBBBb", prefix, 7, 93, 123, 5, 4, 4, 11, 0, 0, -39)
        + noise
        + iq
    )
    packet = raw + zlib.crc32(raw).to_bytes(4, "little")
    port.read.side_effect = [b"noise" + raw + b"oops" + packet[:-1], packet[-1:]]
    assert lab.read(0, True) == []
    assert lab.read(0, True) == [
        (93, 123, 4, 4, 11, 0, -39, 0, iq, 5, -90 if noise else None)
    ]
    assert lab.crc[0] == 1 and not lab.buf[0]
