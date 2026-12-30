"""Wired mode protocol tests use only in-memory streams and a virtual clock."""

from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO

import pytest

from csi_lab.hardware.iq_mode import ModeError, ModeInfo, WiredModeTransport
from tools.acceptance.iq_mode import SimulatedWire


def matches(wire, action):
    return [parts for _, parts in wire.messages if parts[0] == action]


def test_wire_replies_have_one_bounded_line_and_no_untrusted_tokens():
    wire = SimulatedWire()
    board = wire.devices[0]
    frame = (board.info() + "\r\n").encode()
    info = ModeInfo.parse(frame)
    assert (
        info.idle
        and info.state == "valid"
        and info.last_op is None
        and info.running == "csi"
    )
    assert ModeInfo.parse(frame.replace(board.iq_elf.encode(), b"-")).other_elf is None
    for raw in (
        b"",
        b"@MODE 1\n",
        b"@ERR DENIED\n",
        frame + frame,
        frame[:-1],
        frame.replace(b"valid", b"VALID"),
        frame.replace(b"@MODE 1", b"@MODE 0"),
        frame.replace(b"csi", b"legacy"),
        frame.replace(board.iq_elf.encode(), b"1" * 63),
    ):
        with pytest.raises(ModeError):
            ModeInfo.parse(raw)
    with pytest.raises(ValueError):
        board.target("iq\nMINFO")
    with pytest.raises(ValueError):
        replace(board.target("iq"), mac="bad")

    @contextmanager
    def lease(mac, timeout):
        assert mac == board.mac and timeout == 1.0
        yield BytesIO(b" " * 6 + frame)

    port = WiredModeTransport(lease)
    assert port.exchange(board.mac, b"MINFO\n", 1.0) == frame


def test_post_commit_probe_timeout_does_not_repeat_writes(monkeypatch):
    wire = SimulatedWire()
    board = wire.devices[0]
    exchange = wire.exchange
    timed_out = False

    def delay_once(mac, request, timeout):
        nonlocal timed_out
        if not timed_out and request == b"MINFO\n" and matches(wire, "MCOMMIT"):
            timed_out = True
            raise ModeError("MODE_TIMEOUT")
        return exchange(mac, request, timeout)

    monkeypatch.setattr(wire, "exchange", delay_once)
    result = wire.transaction(1).switch([board.target("iq")])
    assert timed_out and result[board.mac].success
    assert len(matches(wire, "MCOMMIT")) == 1


def test_twenty_round_trips_and_idempotent_manual_switch():
    wire = SimulatedWire(2)
    a, b = wire.devices
    for generation in range(1, 21):
        txn = wire.transaction(generation)
        targets = [
            a.target("iq", bridge=True, alternative_path=True),
            b.target("iq"),
            b.target("iq"),
        ]
        start = len(wire.messages)
        result = txn.switch(targets)
        mask = len(wire.messages)
        assert (
            all(r.success for r in result.values()) and a.running == b.running == "iq"
        )
        assert txn.switch(targets) == result and len(wire.messages) == mask
        commands = wire.messages[start:]
        assert [key for key, cmd in commands if cmd[0] == "MCOMMIT"] == [b.mac, a.mac]
        for key, cmd in commands:
            if cmd[0] != "MINFO":
                assert cmd[-1] == key and cmd[1] == result[key].op
            if cmd[0] == "MPREP":
                assert cmd[3:7] == ["iq", a.iq_elf, "10000", str(generation)]
        with pytest.raises(ModeError, match="MODE_OPERATION_CONFLICT"):
            txn.switch([a.target("csi")])
        no_op = wire.transaction(generation).switch([a.target("iq")])
        assert no_op[a.mac].status == "unchanged"
        assert all(r.success for r in txn.restore().values())
        assert a.running == b.running == "csi"
        assert txn.restore() == txn.recovery
    assert a.boots == b.boots == 41
    assert len(matches(wire, "MCOMMIT")) == 80


@pytest.mark.parametrize(
    "fault,status",
    [
        ("prep_ack", "aborted"),
        ("reject_prep", "rejected"),
        ("commit_request", "isolated"),
        ("commit_ack", "confirmed"),
        ("confirm_ack", "confirmed"),
        ("confirm_request", "isolated"),
        ("power_loss", "rolled_back"),
        ("lost_path", "isolated"),
    ],
)
def test_loss_never_reissues_commit(fault, status):
    wire = SimulatedWire()
    board = wire.devices[0]
    board.faults.add(fault)
    txn = wire.transaction(timeout_s=1)
    target = board.target("iq")
    entry = txn.switch([target])[board.mac]
    txn.switch([target])
    assert entry.status == status and entry.success == (status == "confirmed")
    assert len(matches(wire, "MCOMMIT")) <= 1 and len(matches(wire, "MCONFIRM")) <= 1
    if entry.success:
        assert entry.observed.last_op == entry.op
        assert entry.observed.state == "valid" and entry.observed.boot != target.boot
        assert entry.commit_ack == (fault != "commit_ack")
        assert entry.confirmation_ack == (fault != "confirm_ack")
        assert wire.messages[-1][1] == ["MINFO"]
    if status == "aborted":
        assert not board.pending and not matches(wire, "MCOMMIT")
    if status == "rejected":
        assert not matches(wire, "MABORT") and not entry.cleanup_error
    if status == "rolled_back":
        assert board.running == "csi" and entry.error == "MODE_ROLLED_BACK"


def test_preflight_checks_all_devices_before_reserving():
    wire = SimulatedWire(2)
    a, b = wire.devices
    targets = [d.target("iq") for d in wire.devices]
    wire.authorized = False
    blocked = wire.transaction().switch(targets)
    assert blocked[a.mac].error == "NOT_AUTHORIZED" and not wire.messages
    wire.authorized = True
    for bad, code in [
        (replace(targets[1], boot="9" * 16), "MODE_BOOT_CHANGED"),
        (replace(targets[1], bridge=True), "MODE_LAST_BRIDGE"),
        (replace(targets[1], iq_elf="3" * 64), "MODE_IMAGE_MISMATCH"),
        (replace(targets[1], csi_elf="3" * 64), "MODE_IMAGE_MISMATCH"),
    ]:
        assert wire.transaction().switch([targets[0], bad])[b.mac].error == code
    b.idle = False
    assert wire.transaction().switch(targets)[b.mac].error == "MODE_NOT_READY"
    wire.ports[b.mac] = a
    assert wire.transaction().switch(targets)[b.mac].error == "MODE_WRONG_BOARD"
    assert not matches(wire, "MPREP")
    with pytest.raises(ValueError):
        wire.transaction().switch([a.target("iq"), a.target("csi")])
    for settings in [
        {"ttl_ms": 999},
        {"ttl_ms": 30001},
        {"generation": 0},
        {"generation": 2147483648},
    ]:
        with pytest.raises(ValueError):
            wire.transaction(**settings)


def test_rejection_aborts_all_reserved_peers_then_partial_failure_recovers_only_confirmed():
    wire = SimulatedWire(3)
    a, b, c = wire.devices
    targets = [d.target("iq") for d in wire.devices]
    b.generation = 3
    rejected = wire.transaction(2).switch(targets)
    assert rejected[b.mac].error == "DEVICE_PREP_FAILED"
    assert rejected[b.mac].status == "rejected"
    assert [m[-1] for m in matches(wire, "MABORT")] == [a.mac]
    assert all(d.pending is None for d in wire.devices)
    assert not matches(wire, "MCOMMIT")
    b.faults.add("power_loss")
    txn = wire.transaction(4)
    switched = txn.switch(targets)
    assert switched[b.mac].error == "MODE_ROLLED_BACK"
    assert switched[c.mac].status == "aborted"
    assert txn.recovery.keys() == {a.mac} and txn.recovery[a.mac].success
    assert txn.recovery[a.mac].op != switched[a.mac].op
    assert all(d.running == "csi" and d.pending is None for d in wire.devices)


def test_expiry_and_user_cancellation_before_commit():
    wire = SimulatedWire()
    d = wire.devices[0]
    send = wire.exchange
    for expire in (True, False):

        def delayed(mac, request, timeout, expire=expire):
            answer = send(mac, request, timeout)
            if request.startswith(b"MPREP"):
                if expire:
                    wire.advance(1.2)
                else:
                    wire.authorized = False
            return answer

        wire.exchange = delayed
        result = wire.transaction(ttl_ms=1000).switch([d.target("iq")])[d.mac]
        assert result.error == ("MODE_PREP_EXPIRED" if expire else "NOT_AUTHORIZED")
        assert not matches(wire, "MCOMMIT") and d.boots == 1


@pytest.mark.parametrize("fault", ["mac", "elf", "op", "boot", "idle"])
def test_rediscovery_rejects_wrong_physical_board_or_boot_evidence(fault):
    wire = SimulatedWire()
    d = wire.devices[0]
    send = wire.exchange

    def changed(mac, request, timeout):
        answer = send(mac, request, timeout)
        if request.startswith(b"MCOMMIT"):
            if fault == "mac":
                d.mac = "aabbccddeeff"
            elif fault == "elf":
                d.iq_elf = "8" * 64
            elif fault == "op":
                d.last_op = "0" * 16
            elif fault == "boot":
                d.boots = 1
            else:
                d.idle = False
        return answer

    wire.exchange = changed
    result = wire.transaction(timeout_s=0.4).switch([d.target("iq")])
    assert not next(iter(result.values())).success and not matches(wire, "MCONFIRM")
