"""UART-only control without touching an actual S31."""

from types import SimpleNamespace

import pytest

from csi_lab.iq_local import Binding
from tools.acceptance import iq_s31_reset as check
from tools.acceptance.iq_mode import SimulatedWire


def read(local, b, mode):
    cause, ram, largest = (
        (3, 16777216, 16515072) if mode.running == "iq" else (12, 0, 0)
    )
    return check.diagnostic(
        f"@SRESET 1 {mode.running} {mode.boot} {cause} {ram} {largest} 1 CSI-LAB/S31/RESET/1/{mode.running}\n".encode(),
        mode,
    )


@pytest.mark.parametrize(
    "bad",
    [" 12 16777216 16515072", " 3 0 0", " 3 16777216 16100000", " 3 16777216 16777217"],
)
def test_sensor_rejects_invalid_reset_or_memory(bad):
    mode = SimpleNamespace(boot="1" * 16, running="iq", idle=True, state="valid")
    with pytest.raises(ValueError):
        check.diagnostic(
            f"@SRESET 1 iq {mode.boot}{bad} 1 CSI-LAB/S31/RESET/1/iq\n".encode(), mode
        )


def test_requires_preflight_and_never_toggles_reset(monkeypatch):
    wire = SimulatedWire()
    board = wire.devices[0]
    b = Binding(
        model="S31",
        mac=board.mac,
        serial="test",
        csi_elf=board.csi_elf,
        iq_elf=board.iq_elf,
    )
    monkeypatch.setattr(check, "SERIALS", {"test": 2})
    probe = wire.exchange
    monkeypatch.setattr(wire, "exchange", lambda m, r, t: probe(m, r, min(t, 1)))
    initial = {}
    check.run(wire, b, initial, read=read)
    assert initial["stage"] == "preflight" and board.boots == 1
    with pytest.raises(ValueError):
        check.run(wire, b, {}, expected_boot="0" * 16, read=read)
    b.iq_reset = "uart_rts"
    with pytest.raises(ValueError):
        check.run(wire, b, {}, expected_boot=board.boot, read=read)
    b.iq_reset = "software"
    assert all(args == ["MINFO"] for _, args in wire.messages)
    end = {}
    check.run(wire, b, end, expected_boot=board.boot, rounds=3, read=read)
    assert end["success"] and len(end["trips"]) == 3
    assert board.boots == 7 and board.running == "csi"
    assert all(t["iq"]["largest_bytes"] == check.RAM_REQUIRED for t in end["trips"])
