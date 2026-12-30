"""Exercise historical wire formats and cleanup without opening a serial device."""

import json
import zlib
from types import SimpleNamespace

import pytest

from csi_lab.hardware.iq_wired import PROFILES, WiredIQ
from csi_lab.signal.iq_h5 import read_capture
from tools.acceptance.iq_wired import record

C5 = "c5-iq8-20m-179456"
S31 = "s31-iq8-20m-179456"
LONG = "s31-iq8-20m-8257536"
UART = C5 + "-uart4m"


class SerialDouble:
    def __init__(self, profile=C5):
        self.profile = PROFILES[profile]
        self.commands = []
        self.opens = []
        self.pending = b""
        self.port = "test-usb"
        self.t = 0
        self.closed = 0
        self.offset = 0
        self.raw = bytes(range(256)) * (2 * self.profile.pairs // 256)
        self.crc = f"{zlib.crc32(self.raw):08x}"
        self.reply = self.header()
        self.capacity = 8257536
        self.tune_reply = "OK"
        self.info = None
        self.after_read = None
        self.disconnect = False
        self.mac = "010203040506"
        self.boot = "1" * 16
        self.elf = "a" * 64
        self.state = "valid"

    def header(self):
        if self.profile.board == "C5":
            return (
                "IQ8CHAIN 179456 step 25 ready 47011 64554 dma 64552 stop 179456 cycles 2153591 "
                f"missing 0 check 1 signature 1 primed 0 staged 1 1600 14 2304 status ESP_OK crc {self.crc}"
            )
        if self.profile.pairs == 179456:
            return f"DATA 179456 {self.crc} 90 1 8972 179454"
        return f"DATA 8257536 {self.crc} 4096 1 412780 8255490"

    def open(self, port, baud):
        self.opens.append((port, baud))
        return self

    def receiver(self, **options):
        return WiredIQ(
            "test-usb",
            "serial1",
            self.profile.name,
            ports=lambda: [SimpleNamespace(serial_number="serial1", device=self.port)],
            opener=self.open,
            clock=lambda: self.t,
            **options,
        )

    def write(self, line):
        cmd = line.decode().strip()
        self.commands.append(cmd)
        if cmd.startswith("SYNC "):
            answer = cmd
        elif cmd == "MINFO":
            answer = f"@MODE 1 {self.mac} {self.boot} iq {self.elf} {'b' * 64} {self.state} 1 -"
        elif cmd == "INFO":
            answer = self.info or (
                "C5SDR 6 burst 16380"
                if self.profile.board == "C5"
                else f"S31SNAP 2462000000 20000000 {self.capacity}"
            )
        elif cmd in ("FREQ 2412", "FREQ 2437", "FREQ 2462", "FREQ 5785"):
            answer = self.tune_reply
        elif cmd in (
            "IQ8CHAINLONG 179456 1797 8576 7424",
            "REC 179456 1",
            "REC 8257536 1",
        ):
            answer = self.reply
        else:
            raise AssertionError(cmd)
        self.pending = (answer + "\r\n").encode()
        return len(line)

    def read_until(self, delim, size):
        self.t += 0.002
        piece, self.pending = self.pending[: min(size, 9)], self.pending[min(size, 9) :]
        return piece

    def read(self, n):
        if self.disconnect and self.offset:
            raise OSError("detached")
        self.t += 0.045
        piece = self.raw[self.offset : self.offset + min(8191, n)]
        self.offset += len(piece)
        if self.after_read:
            self.after_read()
        return piece

    def close(self):
        self.closed += 1


def armed(rx):
    rx.probe()
    rx.prepare()
    rx.arm()


def test_uart_candidate_requires_mac_elf_and_rechecks_boot():
    port = SerialDouble(UART)
    with pytest.raises(ValueError, match="MAC"):
        port.receiver()
    assert not port.opens
    with port.receiver(mac=port.mac, iq_elf=port.elf) as rx:
        armed(rx)
        rx.capture()
        assert rx.drain() == port.raw
        assert rx.status()["identity_source"] == "MINFO"
        assert port.commands.count("MINFO") == 3
    assert port.opens == [("test-usb", 4_000_000)]


def test_large_receive_queue_and_stalled_tail_do_not_hide_loss():
    port = SerialDouble(S31)
    requested = []
    port.set_buffer_size = lambda rx_size: requested.append(rx_size)
    port.raw = port.raw[:-102]
    with port.receiver() as rx:
        armed(rx)
        rx.capture()
        with pytest.raises(TimeoutError):
            rx.drain()
        assert rx.received() == port.raw and not rx.status()["verified"]
    assert requested == [1024 * 1024] and port.t < 8
    assert port.commands.count("REC 179456 1") == 1


@pytest.mark.parametrize("mhz", [2412, 2437, 2462, 5785])
def test_candidate_tuning_is_exact_and_exported(tmp_path, mhz):
    port = SerialDouble(UART)
    hz = mhz * 1_000_000
    rx = port.receiver(mac=port.mac, iq_elf=port.elf, center_hz=hz)
    ack = record(rx, tmp_path / "capture", "IQ")
    assert port.commands.count(f"FREQ {mhz}") == 1
    assert ack["tune_command"] == f"FREQ {mhz}" and ack["verified"]
    _, meta = read_capture(tmp_path / "capture/capture.h5")
    assert meta["center_hz"] == meta["wire"]["center_hz"] == hz
    assert PROFILES[UART].center_hz == 5_785_000_000


@pytest.mark.parametrize(
    "name,hz",
    [
        (UART, 2_412_000_001),
        (UART, 2_440_000_000),
        (UART, 2412),
        (UART, 2_412_000_000.0),
        (S31, 2_412_000_000),
        (LONG, 2_437_000_000),
        (C5, 2_412_000_000),
    ],
)
def test_frequency_mismatch_fails_before_open(name, hz):
    port = SerialDouble(name)
    with pytest.raises(ValueError, match="频率"):
        port.receiver(mac=port.mac, iq_elf=port.elf, center_hz=hz)
    assert not port.opens


def test_old_candidate_denies_new_frequency_without_capture():
    port = SerialDouble(UART)
    with port.receiver(mac=port.mac, iq_elf=port.elf, center_hz=2_412_000_000) as rx:
        rx.probe()
        assert not any(c.startswith("FREQ") for c in port.commands)
        port.tune_reply = "ERR command"
        with pytest.raises(ValueError, match="拒绝"):
            rx.prepare()
        with pytest.raises(RuntimeError):
            rx.arm()
        assert not rx.status()["trigger_requested"]


@pytest.mark.parametrize(
    "field,new",
    [
        ("mac", "123456789012"),
        ("boot", "0" * 16),
        ("elf", "c" * 64),
        ("state", "pending"),
    ],
)
def test_uart_candidate_identity_drift_blocks_capture(field, new):
    port = SerialDouble(UART)
    with port.receiver(mac=port.mac, iq_elf=port.elf) as rx:
        armed(rx)
        setattr(port, field, new)
        with pytest.raises(ValueError, match="身份"):
            rx.capture()
    assert not any(cmd.startswith("IQ8") for cmd in port.commands)


@pytest.mark.parametrize("profile", [C5, S31, LONG])
def test_full_round_trip_and_one_host_trigger(profile):
    port = SerialDouble(profile)
    with port.receiver() as rx:
        armed(rx)
        assert port.offset == 0 and rx.status()["trigger_requested"] is False
        rx.capture()
        with pytest.raises(RuntimeError):
            rx.capture()
        assert rx.drain() == rx.drain() == port.raw
        assert rx.status()["stage"] == "complete"
        assert rx.status()["crc32"] == port.crc
    assert rx.received() == port.raw
    rx.release()
    assert port.closed == 1 and rx.status()["released"]
    if profile == C5:
        assert port.opens == [("test-usb", 115200)]
        assert port.commands[0].startswith("SYNC ")
        assert port.commands[1:] == [
            "INFO",
            "FREQ 5785",
            "IQ8CHAINLONG 179456 1797 8576 7424",
        ]
    else:
        assert port.opens == [("test-usb", 2000000)]
        assert port.commands == ["INFO", "INFO", f"REC {port.profile.pairs} 1"]


def test_requires_bound_identity_and_an_allowed_profile():
    with pytest.raises(ValueError):
        WiredIQ("USB1", "serial1", "c5-iq8-20m-1234")
    port = SerialDouble()
    port.port = "other"
    with port.receiver() as rx, pytest.raises(ValueError, match="序列号"):
        rx.probe()
    assert not port.opens and not port.commands
    port.port = "test-usb"
    with port.receiver() as rx:
        armed(rx)
        port.port = "other"
        with pytest.raises(ValueError, match="序列号"):
            rx.capture()
    assert not rx.status()["trigger_requested"]


@pytest.mark.parametrize(
    "profile,reply",
    [
        (C5, "C61SDR 6 burst 16380"),
        (S31, "S31SNAP 2412000000 20000000 8257536"),
        (S31, "S31SNAP 2462000000 10000000 8257536"),
        (S31, "DATA 179456"),
    ],
)
def test_rejects_wrong_model_or_profile_and_out_of_order_reply(profile, reply):
    port = SerialDouble(profile)
    port.info = reply
    with port.receiver() as rx, pytest.raises(ValueError):
        armed(rx)
    assert not rx.status()["trigger_requested"] and port.closed == 1


def test_s31_capacity_rechecked_before_arming():
    port = SerialDouble(S31)
    with port.receiver() as rx:
        rx.probe()
        port.capacity = 4032
        with pytest.raises(ValueError, match="缓存不足"):
            rx.prepare()
    assert port.commands == ["INFO", "INFO"]


@pytest.mark.parametrize(
    "action,error",
    [
        ("expired", TimeoutError),
        ("cancel", InterruptedError),
    ],
)
def test_one_time_permit_expires_or_is_cancelled(action, error):
    port = SerialDouble()
    with port.receiver() as rx:
        armed(rx)
        if action == "expired":
            port.t += 6
        else:
            rx.abort()
        with pytest.raises(error):
            rx.capture()
        with pytest.raises(RuntimeError):
            rx.capture()
    assert not rx.status()["trigger_requested"]


@pytest.mark.parametrize(
    "reply",
    [
        "ERR DMA_SEQUENCE 1 1 0",
        "x" * 2050,
        "DATA 179456 2f9be7c1 90 1 8972 179454",
        (
            "IQ8CHAIN 179456 step 17 ready 47011 64554 dma 64552 stop 0 cycles 1999590 "
            "missing 0 check 0 signature 0 status ESP_OK crc 00000000"
        ),
    ],
)
def test_bad_header_never_waits_for_payload(reply):
    port = SerialDouble()
    port.reply = reply
    with port.receiver() as rx, pytest.raises(ValueError):
        armed(rx)
        rx.capture()
    assert not rx.status()["verified"] and not port.offset and port.closed == 1


@pytest.mark.parametrize(
    "fault,exc",
    [
        ("cancel", InterruptedError),
        ("crc", ValueError),
        ("short", TimeoutError),
        ("disconnect", OSError),
    ],
)
def test_draining_faults_do_not_discard_received_bytes_or_retry(fault, exc):
    port = SerialDouble()
    with port.receiver() as rx:
        armed(rx)
        rx.capture()
        if fault == "cancel":
            port.after_read = rx.abort
        if fault == "crc":
            port.raw = port.raw[::-1]
        if fault == "short":
            port.raw = port.raw[:-1]
        if fault == "disconnect":
            port.disconnect = True
        with pytest.raises(exc):
            rx.drain()
        with pytest.raises(RuntimeError):
            rx.capture()
    assert rx.received() == port.raw[: port.offset] and port.offset > 0
    assert not rx.status()["verified"] and port.closed == 1


def test_standalone_attempt_preserves_failures_and_verified_export(tmp_path):
    port = SerialDouble(S31)
    result = record(port.receiver(), tmp_path / "success", "QI")
    assert result["h5_verified"]
    raw, meta = read_capture(tmp_path / "success" / "capture.h5")
    assert raw == port.raw and meta["wire"]["crc32"] == port.crc
    assert not meta["order_verified"] and meta["sync"] == "unknown"
    failed = SerialDouble()
    failed.disconnect = True
    with pytest.raises(OSError, match="detached"):
        record(failed.receiver(), tmp_path / "failure", "IQ")
    status = json.loads((tmp_path / "failure" / "status.json").read_text("utf-8"))
    assert status["error"] == "detached" and not status["h5_verified"]
    assert (tmp_path / "failure" / "unverified.partial").read_bytes() == failed.raw[
        : failed.offset
    ]
    with pytest.raises(FileExistsError):
        record(failed.receiver(), tmp_path / "failure", "IQ")
