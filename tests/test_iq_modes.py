"""Hub mode operations on a temporary Store and an in-memory transport."""

from threading import Event

import pytest
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_layouts import rejected
from test_plans import checked

from csi_lab import control, iq_modes
from csi_lab.app import create_app
from csi_lab.http import Problem
from csi_lab.store import one, uid
from tools.acceptance.iq_mode import SimulatedWire

hub = hub_fixture


def setup(hub):
    service = hub.app.state.iq_modes
    wire = SimulatedWire()
    board = wire.devices[0]
    with service.store.transaction(True) as cx:
        cx.execute("UPDATE device SET physical_id=? WHERE firmware_id=0", (board.mac,))
        device = one(cx, "SELECT * FROM device WHERE firmware_id=0")
    service.transport = wire
    service.bindings[board.mac] = iq_modes.WiredBinding(
        "C5", board.csi_elf, board.iq_elf
    )
    target = {
        "device_id": device["device_id"],
        "version": device["version"],
        "boot_id": board.boot,
        "target": "iq",
    }
    return (
        service,
        wire,
        f"devices/{device['device_id']}/capabilities",
        {"operation_id": uid(), "targets": [target]},
    )


def submit(c, body, key=None):
    return c.post("mode-operations", headers=headers(key or uid()), json=body)


def outcome(c, body):
    service = c.app.state.iq_modes
    # Queue behind the active command. No sleeps or physical device polling.
    service.pool.submit(lambda: None).result(timeout=8)
    return checked(c.get("mode-operations/" + body["operation_id"]))


def test_unconfigured_or_untrusted_never_contacts_board(hub):
    service, wire, url, body = setup(hub)
    service.bindings.clear()
    assert checked(hub.get(url))["configured"] is False
    rejected(submit(hub, body), 409, "MODE_UNSUPPORTED")
    board = wire.devices[0]
    service.bindings[board.mac] = iq_modes.WiredBinding(
        "S31", board.csi_elf, board.iq_elf
    )
    assert not checked(hub.get(url))["available"]
    rejected(submit(hub, body), 409, "MODE_UNSUPPORTED")
    assert not wire.messages
    assert client(hub.app).get(url).status_code == 401


def test_wireless_controls_are_explicit_and_admin_only(hub):
    from csi_lab.hardware.iq_mode import ModeInfo

    service, wire, path, body = setup(hub)
    board = wire.devices[0]
    bridge = "acefacefabcd"
    service.bindings[board.mac] = iq_modes.WiredBinding(
        "C5", board.csi_elf, board.iq_elf, via=bridge
    )
    wire.routes = {}
    wire.observed = {}
    assert checked(hub.get(path))["via"] == bridge
    rejected(submit(hub, body), 409, "MODE_PROBE_REQUIRED")
    assert not wire.messages
    query = path.replace("/capabilities", "/probe-bridge")
    assert client(hub.app).post(query, json={}).status_code == 401
    exchange = wire.exchange

    def relay(mac, req, timeout, *, refresh_bridge=False):
        result = exchange(mac, req, min(timeout, 1))
        if refresh_bridge:
            wire.observed[mac] = ModeInfo.parse(result)
            wire.routes[mac] = bridge
        return result

    wire.exchange = relay
    assert checked(hub.post(query, headers=headers(uid()), json={}))["can_switch"]
    assert len(wire.messages) == 1
    checked(submit(hub, body))
    assert outcome(hub, body)["state"] == "completed"


def test_authorization_device_lock_and_exactly_one_submission(hub):
    service, wire, url, body = setup(hub)
    invite = checked(
        hub.post("access/invitations", json={"name": "tablet", "kind": "client"})
    )
    phone = client(hub.app)
    auth(phone, invite["code"], "pair")
    assert phone.get(url).status_code == 403
    rejected(submit(phone, body), 403, "WRONG_SCOPE")
    assert not wire.messages
    current = checked(hub.get(url))
    assert current["application"] == "csi" and current["can_switch"]
    target = body["targets"][0]
    rejected(
        submit(hub, {**body, "targets": [{**target, "version": 999}]}),
        409,
        "DEVICE_CHANGED",
    )
    rejected(
        submit(hub, {**body, "targets": [target, {**target, "target": "csi"}]}),
        422,
        "MODE_TARGET_CONFLICT",
    )
    parked = Event()
    hold = service.pool.submit(parked.wait, 15)
    try:
        response = submit(hub, body, "switch")
        assert response.status_code == 202 and response.json()["state"] == "queued"
        pending = checked(hub.get(url))
        assert (
            not pending["available"] and pending["operation_id"] == body["operation_id"]
        )
        assert submit(hub, body, "switch").headers["Idempotency-Replayed"] == "true"
        assert checked(submit(hub, body))["state"] == "queued"
        rejected(submit(hub, {**body, "operation_id": uid()}), 409, "MODE_BUSY")
        rejected(
            submit(hub, {**body, "targets": [{**target, "target": "csi"}]}),
            409,
            "MODE_OPERATION_CONFLICT",
        )
        with (
            service.store.transaction(True) as cx,
            pytest.raises(Problem, match="MODE_BUSY"),
        ):
            control.reserve(cx, None, None, None, None)
    finally:
        parked.set()
        hold.result(timeout=2)
    result = outcome(hub, body)
    assert result["state"] == "completed" and result["version"] == 3
    (entry,) = result["results"]
    assert (
        entry["observed"]["boot"] != target["boot_id"]
        and entry["status"] == "confirmed"
    )
    assert checked(hub.get(url))["application"] == "iq"
    assert checked(submit(hub, body))["state"] == "completed"
    assert sum(command[0] == "MCOMMIT" for _, command in wire.messages) == 1
    assert phone.get("mode-operations/" + body["operation_id"]).status_code == 403


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("commit_ack", "completed"),
        ("power_loss", "failed"),
        ("confirm_ack", "completed"),
        ("reject_prep", "failed"),
    ],
)
def test_no_resend_when_wire_acks_are_lost(hub, fault, expected):
    _, wire, _, body = setup(hub)
    wire.devices[0].faults.add(fault)
    checked(submit(hub, body))
    report = outcome(hub, body)
    assert report["state"] == expected
    assert sum(m[0] == "MCOMMIT" for _, m in wire.messages) == int(
        fault != "reject_prep"
    )
    if fault == "reject_prep":
        assert report["results"][0]["status"] == "rejected"
        assert not any(m[0] == "MABORT" for _, m in wire.messages)
    if fault == "power_loss":
        assert report["error"] == "MODE_ROLLED_BACK"


def test_expired_authority_cannot_run_queued_action(hub):
    service, wire, _, body = setup(hub)
    gate = Event()
    service.pool.submit(gate.wait, 15)
    try:
        checked(submit(hub, body))
        with service.store.transaction(True) as cx:
            cx.execute("UPDATE mode_operation SET deadline=1")
    finally:
        gate.set()
    result = outcome(hub, body)
    assert result["state"] == "failed" and result["error"] == "NOT_AUTHORIZED"
    assert not wire.messages


def test_restart_quarantines_unfinished_operation_without_replaying(
    tmp_path, monkeypatch
):
    with client(create_app(tmp_path, "first")) as c:
        auth(c)
        service, wire, _, body = setup(c)
        monkeypatch.setattr(service, "submit", lambda key, token: None)
        checked(submit(c, body))
        assert outcome(c, body)["state"] == "queued"
    with client(create_app(tmp_path, "next")) as c:
        auth(c, "next")
        result = outcome(c, body)
        assert result["state"] == "isolated" and result["error"] == "HUB_RESTARTED"
        assert not wire.messages
