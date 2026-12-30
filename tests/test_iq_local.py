"""An IQ cable is bound to the USB-UART bridge, never to a stale COM number."""

from types import SimpleNamespace

import pytest

from csi_lab.hardware.iq_mode import ModeError, ModeInfo
from csi_lab.iq_local import Binding, LocalModes, WirelessLeaf

MAC = "abcdef123456"
BOOT = "a" * 16
CSI = "b" * 64
IQ = "c" * 64


class UART:
    def __init__(self, raw):
        self.raw = raw
        self.writes = []
        self.closed = False

    def write(self, value):
        self.writes.append(value)
        return len(value)

    def readline(self, size):
        return self.raw[:size]

    def close(self):
        self.closed = True


def binding(model):
    return Binding(model=model, mac=MAC, serial="abc123", csi_elf=CSI, iq_elf=IQ)


def test_relay_only_whitelisted_target_and_pinned_bridge_boot():
    from csi_lab.hardware.iq_mode import ModeTransaction
    from tools.acceptance.iq_mode import SimulatedWire

    simulated = SimulatedWire()
    device = simulated.devices[0]
    leaf = WirelessLeaf(
        model="C5",
        mac=device.mac,
        via=MAC,
        csi_elf=device.csi_elf,
        iq_elf=device.iq_elf,
    )
    bridge = binding("C5")
    with pytest.raises(ValueError):
        LocalModes([bridge], leaves=[leaf])
    bridge.bridge = True
    meta = SimpleNamespace(
        device="COM44", vid=0x1A86, pid=0x55D3, serial_number=bridge.serial
    )
    calls = []
    boot = BOOT

    class Relay(UART):
        def write(self, raw):
            calls.append(raw)
            if raw == b"MINFO\n":
                self.raw = f"@MODE 1 {MAC} {boot} csi {CSI} {IQ} valid 1 -\n".encode()
            else:
                frame = f"WBR {boot} {leaf.mac} ".encode()
                assert len(raw) <= 192 and raw.startswith(frame)
                response = simulated.exchange(leaf.mac, raw[len(frame) :], 1)
                self.raw = f"@WBR {leaf.mac} ".encode() + response
            return len(raw)

    manager = LocalModes(
        [bridge], leaves=[leaf], ports=lambda: [meta], opener=lambda p, b: Relay(b"")
    )

    def inspect():
        return manager.exchange(leaf.mac, b"MINFO\n", 1, refresh_bridge=True)

    inspect()
    count = len(calls)
    for cmd in (
        b"RUN\n",
        b"MINFO\nRUN\n",
        b"MPREP e " + device.boot.encode() + b" X\n",
    ):
        with pytest.raises(ModeError):
            manager.exchange(leaf.mac, cmd, 1)
    assert len(calls) == count
    tx = ModeTransaction(manager, generation=1, authorized=lambda: True)
    assert tx.switch([device.target("iq")])[leaf.mac].success
    assert tx.restore()[leaf.mac].success
    boot = "2" * 16
    with pytest.raises(ModeError, match="MODE_BRIDGE_CHANGED"):
        manager.exchange(leaf.mac, b"MINFO\n", 1)
    assert calls[-1] == b"MINFO\n"
    assert ModeInfo.parse(inspect()).running == "csi"


@pytest.mark.parametrize(
    ("model", "vid", "pid", "rate"),
    [("C5", 0x1A86, 0x55D3, 4000000), ("S31", 0x10C4, 0xEA60, 2000000)],
)
def test_binding_and_switch(model, vid, pid, rate):
    b = binding(model)
    ports = [SimpleNamespace(device="COM9", vid=vid, pid=pid, serial_number=b.serial)]
    calls = []

    def opener(port, baud):
        raw = f"@MODE 1 {MAC} {BOOT} iq {IQ} {CSI} valid 1 -\n".encode()
        uart = UART(raw if baud == rate else b"")
        calls.append((port, baud, uart))
        return uart

    link = LocalModes([b], ports=lambda: ports, opener=opener)
    assert not calls
    with pytest.raises(ModeError):
        link.exchange(MAC, b"RUN 50\n", 1)
    assert not calls
    assert ModeInfo.parse(link.exchange(MAC, b"MINFO\n", 1)).boot == BOOT
    assert calls[-1][1] == rate and all(port.closed for _, _, port in calls)
    ports[0].device = "COM25"
    command = f"MABORT {'f' * 16} {BOOT} {MAC}\n".encode()
    link.exchange(MAC, command, 1)
    assert calls[-1][:2] == ("COM25", rate)
    assert calls[-1][2].writes == [command]
    old = len(calls)
    ports[0].serial_number = "other"
    with pytest.raises(ModeError):
        link.exchange(MAC, command, 1)
    assert len(calls) == old


@pytest.mark.parametrize("truncated", [b"@MODE 1 bad\n", b"@MODE 1 partial"])
def test_s31_malformed_boot_reply_only_retries_discovery(truncated):
    b = binding("S31")
    port = SimpleNamespace(
        device="COM8", vid=0x10C4, pid=0xEA60, serial_number=b.serial
    )
    raw = f"@MODE 1 {MAC} {BOOT} iq {IQ} {CSI} valid 1 -\n".encode()
    calls = []

    def opener(_, baud):
        wire = UART(truncated if baud == 921600 else raw)
        calls.append(wire)
        return wire

    link = LocalModes([b], ports=lambda: [port], opener=opener)
    assert link.exchange(MAC, b"MINFO\n", 1) == raw
    assert len(calls) == 2
    assert all(wire.writes == [b"\nMINFO\n"] and wire.closed for wire in calls)
    raw = raw.replace(MAC.encode(), b"123456abcdef")
    with pytest.raises(ModeError, match="MODE_WRONG_BOARD"):
        link.exchange(MAC, b"MINFO\n", 1)
    assert len(calls) == 3


def test_no_ambiguous_mapping():
    with pytest.raises(ValueError):
        LocalModes([binding("S31"), binding("C5")])


def test_csi_after_switch_requires_one_version_per_group(monkeypatch):
    from csi_lab import inventory
    from csi_lab.capacity import range_issue
    from csi_lab.http import Problem

    group = {
        "tx_device_id": "s31",
        "tx_path": "usb",
        "rx": [{"role": "R", "device_id": "c5", "path": "usb"}],
    }
    devices = {
        d: {"hardware_id": d, "info": {"firmware": "0.6.0", "protocols": [3]}}
        for d in ("c5", "s31")
    }
    assert range_issue(devices["s31"]["info"]) is None
    assert range_issue({"firmware": "0.6.0", "protocols": [1, 3]})
    monkeypatch.setattr(inventory, "rows", lambda *args: [])
    monkeypatch.setattr(
        inventory, "resolve", lambda cx, links, spec, *args: devices[spec["device_id"]]
    )
    assert len(inventory.bind_paths(None, {}, group, {}, 100)[1]) == 2
    devices["s31"]["info"]["firmware"] = "0.5.0"
    with pytest.raises(Problem) as err:
        inventory.bind_paths(None, {}, group, {}, 100)
    assert err.value.error["code"] == "BAD_PROTOCOL"


def test_s31_reconnect_discards_stale_uart_prefix():
    board = binding("S31")
    port = SimpleNamespace(
        device="COM8", vid=0x10C4, pid=0xEA60, serial_number=board.serial
    )
    replies = iter(
        (b"ERR ARG\n", f"@MODE 1 {MAC} {BOOT} iq {IQ} {CSI} valid 1 -\n".encode())
    )
    uart = UART(b"")
    uart.readline = lambda n: next(replies)
    link = LocalModes(
        [board],
        ports=lambda: [port],
        opener=lambda name, rate: uart if rate == 2000000 else UART(b""),
    )
    assert ModeInfo.parse(link.exchange(MAC, b"MINFO\n", 1)).running == "iq"
    assert uart.writes == [b"\nMINFO\n"]


@pytest.mark.parametrize("ack", ["match", "wrong", "lost", "partial", "original"])
def test_s31_only_pulses_after_exact_commit_ack(ack, monkeypatch):
    b = binding("S31")
    b.iq_reset = "uart_rts" if ack != "original" else "software"
    port = SimpleNamespace(
        device="COM8", vid=0x10C4, pid=0xEA60, serial_number=b.serial
    )
    op = "f" * 16
    events = []

    class ResetUART(UART):
        def __setattr__(self, key, value):
            if key == "rts":
                events.append(value)
            super().__setattr__(key, value)

    reply = f"@COMMIT {op}\n".encode()
    msg = {
        "lost": b"",
        "wrong": b"@COMMIT 1111111111111111\n",
        "partial": reply[:-1],
    }.get(ack, reply)
    uart = ResetUART(f"@MODE 1 {MAC} {BOOT} csi {CSI} {IQ} valid 1 -\n".encode())
    link = LocalModes([b], ports=lambda: [port], opener=lambda name, rate: uart)
    monkeypatch.setattr("csi_lab.iq_local.sleep", events.append)
    link.exchange(MAC, b"MINFO\n", 1)
    assert not events
    uart.raw = msg
    link.exchange(MAC, f"MCOMMIT {op} {BOOT} {MAC}\n".encode(), 1)
    assert events == ([True, 0.18, False] if ack == "match" else [])


def test_rts_reset_never_assumed_for_c5():
    with pytest.raises(ValueError):
        LocalModes([binding("C5").model_copy(update={"iq_reset": "uart_rts"})])
