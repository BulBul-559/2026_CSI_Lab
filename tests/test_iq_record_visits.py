"""One explicitly confirmed visit, no automatic continuation across UE positions."""

from copy import deepcopy

import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_capture import lab as lab_fixture
from test_iq_plans import experiment, publish
from test_iq_recording import MAC, Adapter
from test_layouts import rejected
from test_plans import checked

from csi_lab.iq_capture import local_adapter
from csi_lab.store import one, uid

hub = hub_fixture
lab = lab_fixture


class Visit:
    def __init__(self, hub, bench=None):
        self.c = hub
        self.service = hub.app.state.iq_recording
        slot = 0 if bench and bench.model == "C5" else 2
        mac = bench.mac if bench else MAC
        if bench:
            self.service.adapter = local_adapter(
                bench.modes,
                bench.approvals,
                authorized=self.service.authorized,
                owns_lease=self.service.owns_lease,
            )
        else:
            self.service.adapter = Adapter(self.service)
        with self.service.store.transaction(True) as cx:
            cx.execute(
                "UPDATE device SET physical_id=? WHERE firmware_id=?", (mac, slot)
            )
            d = one(cx, "SELECT device_id FROM device WHERE firmware_id=?", slot)
        body = experiment(hub)
        if bench:
            body["plan"].update(center_hz=bench.center, silence="window")
            body["plan"]["rx"][0].update(
                device=d["device_id"], profile=bench.profile["id"]
            )
        self.job = "jobs/" + body["job_id"]
        self.body = body
        self.ids = [self.add(i) for i in (1, 2, 3)]
        self.url = "iq/stations/" + self.ids[0] + "/visit"

    def add(self, n, *, other=False, hz=None):
        body = deepcopy(self.body)
        body.update(
            name=f"监听 {n}", job_version=checked(self.c.get(self.job))["version"]
        )
        p = body["plan"]
        p["capture"]["rounds"] = n
        if other:
            locs = checked(self.c.get(self.job + "/locations"))["items"]
            p["rx"][0]["location"] = locs[1]["location_id"]
        if hz:
            p["center_hz"] = hz
        return publish(self.c, body)["station_ids"][0]

    def view(self):
        return checked(self.c.get(self.url))

    def prepare(self, scope="remaining", mode="batch"):
        self.data = {
            "scope": scope,
            "mode": mode,
            "visit_hash": self.view()["visit_hash"],
        }
        return self.c.post(
            self.url + "/prepare", headers=headers(uid()), json=self.data
        )

    def options(self, scope="remaining", mode="batch"):
        pre = checked(self.prepare(scope, mode))
        return {
            "headers": headers(uid()),
            "json": {
                **self.data,
                "confirmation_id": pre["confirmation_id"],
                "position_confirmed": True,
            },
        }

    def start(self, options=None):
        return self.c.post(self.url + "/start", **(options or self.options()))

    def finish(self):
        self.service.pool.submit(lambda: None).result(timeout=15)
        return self.view()

    def review(self, index, decision):
        row = self.view()["items"][index]["latest"]
        return checked(
            self.c.post(
                "iq/runs/" + row["run_id"] + "/review",
                headers=headers(uid(), row["version"]),
                json={"decision": decision},
            )
        )


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_same_site_and_retake_only_rejected_with_verified_restores(hub, lab):
    v = Visit(hub, lab)
    other = v.add(4, other=True)
    assert v.view()["remaining"] == v.ids and other not in v.ids
    opts = v.options()
    assert set(lab.commands) == {"MINFO"}
    started = checked(v.start(opts))
    assert started["station_ids"] == v.ids
    assert checked(v.start(opts)) == started
    first = v.finish()
    assert first["waiting_review"] == v.ids, first
    assert first["remaining"] == first["rejected"] == []
    assert not first["active_run_id"]
    assert all(x["latest"]["visit_id"] == started["visit_id"] for x in first["items"])
    assert lab.commands.count("MCOMMIT") == 6
    rejected(v.prepare(), 409, "IQ_REVIEW_REQUIRED")
    v.review(0, "rejected")
    v.review(1, "accepted")
    rejected(v.prepare("rejected"), 409, "IQ_REVIEW_REQUIRED")
    v.review(2, "rejected")
    assert v.view()["rejected"] == v.ids[::2]
    rejected(v.prepare("remaining"), 409, "IQ_VISIT_EMPTY")
    another = checked(v.start(v.options("rejected")))
    assert another["station_ids"] == v.ids[::2]
    retried = v.finish()
    assert retried["waiting_review"] == v.ids[::2] and not retried["rejected"]
    assert (
        retried["items"][1]["latest"]["run_id"] == first["items"][1]["latest"]["run_id"]
    )
    assert lab.commands.count("MCOMMIT") == 10
    assert lab.device.running == "csi"
    with v.service.store.transaction() as cx:
        assert not one(cx, "SELECT 1 FROM iq_run WHERE station_id=?", other)
        assert one(cx, "SELECT count(*) n FROM iq_run")["n"] == 5


def test_repeated_location_keeps_separate_visits(hub):
    v = Visit(hub)
    body = deepcopy(v.body)
    body["job_version"] = checked(hub.get(v.job))["version"]
    locs = checked(hub.get(v.job + "/locations"))["items"]
    body["stations"] = [
        {"rx": [{"role": "R1", "location_id": locs[i]["location_id"]}]}
        for i in [0, 1, 0]
    ]
    first, middle, last = publish(hub, body)["station_ids"]
    assert v.view()["remaining"] == [*v.ids, first]
    for key in [middle, last]:
        view = checked(hub.get("iq/stations/" + key + "/visit"))
        assert view["remaining"] == [key]


def test_manual_remains_single_and_checks_cached_confirmation(hub):
    v = Visit(hub)
    unsupported = v.add(4, hz=2412000000)
    assert v.view()["remaining"] == v.ids
    assert v.view()["items"][-1]["station_id"] == unsupported
    assert not v.view()["items"][-1]["available"]
    opts = v.options(mode="manual")
    edited = deepcopy(opts)
    edited["json"]["mode"] = "batch"
    rejected(v.start(edited), 409, "IQ_CONFIRM")
    checked(v.start(opts))
    row = v.finish()
    assert row["waiting_review"] == v.ids[:1]
    assert row["remaining"] == v.ids[1:]
    v.review(0, "accepted")
    opts = v.options(mode="manual")
    v.add(5)
    rejected(v.start(opts), 409, "IQ_VISIT_CHANGED")


@pytest.mark.parametrize("fault", ["boot", "crc", "stop", "restore"])
def test_auto_handoff_stops_on_unproven_boot_or_error(hub, fault):
    v = Visit(hub)
    # This adapter's synthetic restore cannot prove the observed next boot.
    if fault == "crc":
        checked(v.start(v.options(mode="manual")))
        v.finish()
        v.review(0, "accepted")
    v.service.adapter.fault = fault
    started = checked(v.start())
    if fault == "stop":
        assert v.service.adapter.armed.wait(5)
        row = v.view()["items"][0]["latest"]
        assert row["run_id"] == started["run_id"]
        rejected(
            hub.post(v.url + "/stop", headers=headers(uid()), json={"visit_id": uid()}),
            409,
            "IQ_DONE",
        )
        opts = {"headers": headers(uid()), "json": {"visit_id": started["visit_id"]}}
        stopped = checked(hub.post(v.url + "/stop", **opts))
        assert stopped["run_id"] == row["run_id"]
        assert checked(hub.post(v.url + "/stop", **opts)) == stopped
    data = v.finish()
    assert not data["active_run_id"]
    assert data["items"][-1]["latest"] is None
    if fault == "boot":
        assert data["items"][0]["latest"]["visit_error"]
        assert data["waiting_review"] == v.ids[:1]
    else:
        i = 1 if fault == "crc" else 0
        assert data["items"][i]["latest"]["state"] in ("incomplete", "interrupted")
        assert not data["waiting_review"]
