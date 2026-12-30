"""Local consent, station binding and non-repeating failure of scheduled captures."""

import json

import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_anchor_archive import MockAnchor
from test_iq_plans import publish
from test_iq_schedule import mixed, setup
from test_layouts import rejected
from test_plans import checked

from csi_lab.app import create_app
from csi_lab.store import uid
from tools.acceptance.support import auth, client

hub = hub_fixture


class Probe(MockAnchor):
    checks = 0
    reboot = False

    def check(self, doc):
        self.checks += 1
        pre = super().check(doc)
        if self.reboot:
            pre["before"][pre["plan"]["tx"]]["boot"] = "f" * 16
        return pre


def station(hub, factory=mixed):
    _, body = factory(hub)
    record = publish(hub, body)
    root = "iq/stations/" + record["station_ids"][0]
    page = f"iq/plans/{record['plan_version_id']}/stations"
    return (
        root,
        page,
        {"plan_hash": record["plan_hash"], "transmission_confirmed": True},
    )


def post(hub, path, body, key=None):
    return hub.post(path, headers=headers(key or uid()), json=body)


def test_disabled_and_paired_clients_cannot_probe_or_transmit(hub, tmp_path):
    with pytest.raises(ValueError, match="主动"):
        create_app(tmp_path / "no-binding", iq_anchor=True)
    base, page, data = station(hub)
    view = checked(hub.get(page))
    assert view["readout"] == "anchor" and not view["available"]
    rejected(post(hub, base + "/prepare", data), 409, "IQ_UNAVAILABLE")
    probe = hub.app.state.iq_recording.anchor = Probe()
    local = checked(hub.get(page))
    assert local["available"] and local["slots_us"] == [2000, 4500]
    other = client(hub.app)
    invitation = hub.post(
        "access/invitations", json={"name": "手机", "kind": "client"}
    ).json()
    auth(other, invitation["code"], "pair")
    assert not checked(other.get(page))["available"]
    rejected(post(other, base + "/prepare", data), 403, "WRONG_SCOPE")
    assert probe.checks == probe.calls == 0


@pytest.mark.parametrize("factory", [mixed, setup])
def test_confirmation_must_survive_fresh_checks(hub, factory):
    base, _, data = station(hub, factory)
    probe = hub.app.state.iq_recording.anchor = Probe()
    rejected(
        post(hub, base + "/prepare", {"plan_hash": data["plan_hash"]}),
        409,
        "IQ_TX_CONFIRM",
    )
    assert (
        post(hub, base + "/prepare", {**data, "transmission_confirmed": 1}).status_code
        == 422
    )
    assert not probe.checks
    first = checked(post(hub, base + "/prepare", data))
    options = {
        **data,
        "confirmation_id": first["confirmation_id"],
        "position_confirmed": True,
    }
    rejected(
        post(hub, base + "/start", {**options, "position_confirmed": False}),
        422,
        "IQ_CONFIRM",
    )
    rejected(
        post(hub, base + "/start", {**options, "transmission_confirmed": False}),
        409,
        "IQ_TX_CONFIRM",
    )
    assert probe.checks == 1
    probe.reboot = True
    rejected(post(hub, base + "/start", options), 409, "IQ_CONFIRM")
    assert probe.checks == 2 and probe.calls == 0
    with hub.app.state.store.transaction() as cx:
        assert not cx.execute("select 1 from iq_run").fetchone()


@pytest.mark.parametrize("change", ["tx", "rx", "session", "exception"])
def test_reservation_survives_lost_permissions_and_duplicate_start(hub, change):
    base, _, data = station(hub)
    service = hub.app.state.iq_recording

    class Interrupt(Probe):
        def execute(self, doc, pre, *, run_id, authorized, owns_lease, reserve, save):
            self.calls += 1
            report = {"run_id": run_id}
            assert authorized() and owns_lease()
            reserve(report)
            with service.store.transaction(True) as cx:
                snapshot, recovery = cx.execute(
                    "SELECT snapshot,recovery FROM iq_run WHERE run_id=?", (run_id,)
                ).fetchone()
                snap = json.loads(snapshot)
                assert json.loads(recovery) == {
                    "recovery": "trigger_unconfirmed",
                    "anchor": report,
                }
                if change in ("tx", "rx"):
                    board = snap["tx"] if change == "tx" else snap["lanes"][1]
                    cx.execute(
                        "UPDATE device SET version=version+1 WHERE device_id=?",
                        (board["device_id"],),
                    )
                if change == "session":
                    cx.execute("UPDATE client_session SET version=version+1")
            self.lost = not authorized()
            with pytest.raises(PermissionError):
                reserve(report)
            self.prevented = True
            raise OSError("transport interrupted")

    probe = service.anchor = Interrupt()
    first = checked(post(hub, base + "/prepare", data))
    options = {
        **data,
        "position_confirmed": True,
        "confirmation_id": first["confirmation_id"],
    }
    key = uid()
    started = checked(post(hub, base + "/start", options, key))
    service.pool.submit(lambda: None).result(timeout=10)
    assert probe.prevented and probe.lost == (change != "exception")
    assert checked(post(hub, base + "/start", options, key)) == started
    rejected(post(hub, base + "/start", options), 409, "IQ_CONFIRM")
    detail = checked(hub.get("iq/runs/" + started["run_id"]))
    assert detail["state"] == "incomplete" and not detail["segments"]
    assert detail["recovery"]["recovery"] == "trigger_unconfirmed"
    assert probe.calls == 1
