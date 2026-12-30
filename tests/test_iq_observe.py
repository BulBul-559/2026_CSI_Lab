"""Observe without a plan against the dual UART simulator. No serial IO."""

from threading import Event

import pytest
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_iq_capture import Bench
from test_layouts import rejected
from test_plans import checked

from csi_lab import control, iq_modes, iq_observe
from csi_lab.http import Problem
from csi_lab.store import now, one, uid

hub = hub_fixture
BASE = "iq/observe"


def post(c, path, body=None, key=None):
    return c.post(f"{BASE}/{path}", json=body or {}, headers=headers(key or uid()))


@pytest.fixture
def bench(hub, tmp_path, request):
    bench = Bench(tmp_path, getattr(request, "param", "C5"))
    service = hub.app.state.iq_observe
    with service.store.transaction(True) as cx:
        ident = 0 if bench.model == "C5" else 2
        cx.execute(
            "UPDATE device SET physical_id=? WHERE firmware_id=?", (bench.mac, ident)
        )
        device = one(cx, "SELECT * FROM device WHERE firmware_id=?", ident)
    # The Hub owns both the exclusive lease and the simulator service lifetime.
    service.adapter = bench.adapter
    bench.adapter.authorized = service.authorized
    bench.adapter.owns_lease = service.owns_lease
    bench.prepare = {
        "device_id": device["device_id"],
        "center_hz": bench.center,
        "profile": bench.profile["id"],
        "duration_s": 600,
    }
    bench.held, bench.release = Event(), Event()
    bench.hold_after = 1
    read = bench.read

    def block(size):
        if (
            not bench.offset
            and bench.commands.count("IQ8CHAINLONG" if bench.model == "C5" else "REC")
            == bench.hold_after
        ):
            bench.held.set()
            assert bench.release.wait(20)
        return read(size)

    bench.read = block
    # Bound runaway attempts even if a test aborts before requesting stop.
    try:
        yield bench
    finally:
        with service.store.transaction(True) as cx:
            cx.execute("UPDATE iq_observation SET lease_until=0")
        bench.release.set()
        service.pool.submit(lambda: None).result(timeout=10)
        bench.modes.close()


def ready(hub, bench):
    ticket = checked(post(hub, "prepare", bench.prepare))
    return ticket["observation_id"]


def begin(hub, bench):
    key = ready(hub, bench)
    assert bench.commands == ["MINFO"]
    launch = key + "/start"
    nonce = uid()
    checked(post(hub, launch, {"confirmed": True}, nonce))
    assert (
        post(hub, launch, {"confirmed": True}, nonce).headers["Idempotency-Replayed"]
        == "true"
    )
    assert bench.held.wait(8)
    return key


def done(hub, bench):
    bench.release.set()
    service = hub.app.state.iq_observe
    service.pool.submit(lambda: None).result(timeout=10)
    with service.store.transaction() as cx:
        assert not iq_modes._busy(cx)
        for table in ("iq_run", "iq_segment", "asset"):
            assert not one(cx, f"SELECT 1 FROM {table}")
    return checked(hub.get(BASE))["observation"]


def test_unconfigured_read_only_and_local_only(hub):
    assert checked(hub.get(BASE))["options"] == []
    rejected(
        post(
            hub,
            "prepare",
            {"device_id": "bad", "center_hz": 1, "profile": "bad", "duration_s": 5},
        ),
        409,
        "IQ_UNAVAILABLE",
    )
    invite = checked(
        hub.post("access/invitations", json={"name": "tablet", "kind": "client"})
    )
    other = client(hub.app)
    auth(other, invite["code"], "pair")
    assert other.get(BASE).status_code == 403


def test_preflight_is_not_a_lease_and_cannot_reuse_wrong_board(hub, bench):
    assert checked(hub.get(BASE))["options"][0]["profile"] == bench.profile["id"]
    rejected(
        post(hub, "prepare", {**bench.prepare, "duration_s": 601}), 422, "BAD_INPUT"
    )
    rejected(
        post(hub, "prepare", {**bench.prepare, "center_hz": 1}), 409, "IQ_UNAVAILABLE"
    )
    key = ready(hub, bench)
    rejected(post(hub, key + "/start", {"confirmed": False}), 422, "IQ_CONFIRM")
    with hub.app.state.store.transaction() as cx:
        assert not iq_modes._busy(cx)
    bench.device.boots += 1
    rejected(post(hub, key + "/start", {"confirmed": True}), 409, "IQ_CONFIRM")
    assert bench.commands == ["MINFO", "MINFO"]


@pytest.mark.parametrize("bench", ["C5", "S31"], indirect=True)
def test_preview_replaces_old_segments_without_archiving(hub, bench):
    bench.hold_after = 3
    key = begin(hub, bench)
    observation = checked(hub.get(BASE))["observation"]
    assert observation["state"] == "observing" and observation["sequence"] == 2
    assert observation["preview"]["verified"] and observation["gap_ms"] is not None
    assert "preview" not in checked(hub.get(BASE + "?picture=false"))["observation"]
    assert "preview" not in checked(hub.get(BASE + "?after=2"))["observation"]
    assert observation["preview"]["quality"]["warnings"]
    assert checked(post(hub, key + "/lease"))["lease_until"] > now()
    checked(post(hub, key + "/stop"))
    rejected(post(hub, key + "/lease"), 409, "IQ_EXPIRED")
    assert checked(hub.get(BASE))["observation"]["state"] == "stopping"
    final = done(hub, bench)
    assert final["sequence"] == 3 and final["state"] == "ended"
    assert final["recovery"] == "confirmed" and bench.device.running == "csi"
    assert bench.commands.count("MCOMMIT") == 2


def test_mutual_exclusion_with_csi_mode_and_other_iq_owners(hub, bench):
    key = begin(hub, bench)
    rejected(post(hub, "prepare", bench.prepare), 409, "IQ_BUSY")
    with hub.app.state.store.transaction(True) as cx:
        assert iq_modes._busy(cx)
        with pytest.raises(Problem, match="SESSION_BUSY"):
            control.reserve(cx, None, None, None, None)
    target = {
        "device_id": bench.prepare["device_id"],
        "version": 1,
        "boot_id": bench.device.boot,
        "target": "csi",
    }
    rejected(
        hub.post(
            "mode-operations",
            headers=headers(uid()),
            json={"operation_id": uid(), "targets": [target]},
        ),
        409,
        "MODE_BUSY",
    )
    checked(post(hub, key + "/stop"))
    assert done(hub, bench)["state"] == "ended"


@pytest.mark.parametrize("field", ["lease_until", "deadline"])
def test_hidden_tab_or_max_duration_cannot_resume_with_stale_lease(hub, bench, field):
    key = begin(hub, bench)
    with hub.app.state.store.transaction(True) as cx:
        cx.execute(f"UPDATE iq_observation SET {field}=0")
    assert checked(hub.get(BASE))["observation"][field] == 0
    rejected(post(hub, key + "/lease"), 409, "IQ_EXPIRED")
    final = done(hub, bench)
    assert final["state"] == "ended" and final["sequence"] == 1
    assert (
        final["recovery"] == "confirmed" and bench.commands.count("IQ8CHAINLONG") == 1
    )


def test_crc_failure_isolated_no_retry_or_preview(hub, bench):
    bench.corrupt = True
    begin(hub, bench)
    final = done(hub, bench)
    assert final["state"] == "failed" and final["recovery"] == "isolated"
    assert "preview" not in final and final["sequence"] == 0
    assert bench.commands.count("IQ8CHAINLONG") == 1
    assert bench.device.running == "iq"


def test_restart_quarantines_without_touching_devices(hub, bench):
    key = ready(hub, bench)
    with hub.app.state.store.transaction(True) as cx:
        cx.execute("UPDATE iq_observation SET state='queued'")
        iq_observe.recover(cx)
    final = checked(hub.get(BASE))["observation"]
    assert final["state"] == "failed" and final["recovery"] == "isolated"
    rejected(post(hub, key + "/start", {"confirmed": True}), 409, "IQ_CONFIRM")
    assert bench.commands == ["MINFO"]
