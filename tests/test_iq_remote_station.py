"""Local IQW1 station ownership and authorization, with no physical transport."""

from threading import Event

import pytest
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_iq_plans import device_ids, experiment, publish
from test_iq_recording import Adapter, Trial
from test_layouts import rejected
from test_plans import checked

from csi_lab import iq_recording
from csi_lab.iq_capture import CaptureError
from csi_lab.iq_capture_blocks import BlockJournal
from csi_lab.store import uid

hub = hub_fixture
BRIDGE, LEAF = "1" * 12, "2" * 12
PROFILE, HZ = "c5-iq8-20m-179456", 2_462_000_000


class Radio(Adapter):
    def __init__(self, service):
        super().__init__(service)
        self.silence = False
        self.changed = {}
        self.probes = []
        self.resume = Event()
        self.released = False

    def choices(self):
        return [(LEAF, PROFILE, HZ)]

    def route(self, mac, profile, hz):
        assert (mac, profile, hz) == self.choices()[0]
        return "wireless"

    def bridge_mac(self, mac):
        assert mac == LEAF
        return BRIDGE

    def preflight(self, d, p, hz):
        self.probes.append(d["physical_id"])
        return {
            **super().preflight(d, p, hz),
            "readout": "iqw1",
            "experimental": True,
            "csi_elf": "b" * 64,
            "bridge_mac": BRIDGE,
            "bridge_boot_id": "7" * 16,
            "bridge_csi_elf": "c" * 64,
            "bridge_iq_elf": "d" * 64,
            **self.changed,
        }

    def batch(self, pre, stop, rounds, *, journal):
        assert rounds == 1 and isinstance(journal, BlockJournal)
        assert self.service.authorized() and self.service.owns_lease()
        assert self.service._reader.lease
        run = self.service.current[0]
        assert (run["run_id"], run["item_id"]) == (journal.run_id, journal.item_id)
        row = journal.begin(1)
        row.update(released=False, identity_confirmed=False, tag="4" * 32)
        self.armed.set()
        meta = {**pre, "boot_id": "2" * 16, "round": 1, "application": "iq"}
        if self.fault == "hold":
            assert self.resume.wait(10)
            assert not self.service.authorized()
            assert self.service.owns_lease() is stop.is_set()
            raise CaptureError("未完成回读", meta=meta, raw=b"\x01\x02" * 80)
        if self.fault == "empty":
            return
        yield bytes(358912), meta
        assert journal.saved is not None and self.service.authorized()
        self.released = row["released"] = self.fault != "release"
        row["identity_confirmed"] = self.fault != "idle"
        meta.update(
            recovery="confirmed",
            restored_boot_id=pre["boot_id"] if self.fault == "restore" else "3" * 16,
        )


class Wireless(Trial):
    def __init__(
        self, hub, *, bridge_mac=BRIDGE, leaf_mac=LEAF, adapter=None, **change
    ):
        self.c = hub
        self.service = hub.app.state.iq_recording
        self.adapter = self.service.adapter = (
            adapter if adapter is not None else Radio(self.service)
        )
        self.a, self.b, self.s = device_ids(hub)
        with self.service.store.transaction(True) as cx:
            cx.executemany(
                "UPDATE device SET alias=?,physical_id=? WHERE device_id=?",
                [("桥接板", bridge_mac, self.a), ("无线接收板", leaf_mac, self.b)],
            )
        body = experiment(hub)
        p = body["plan"]
        p.update(
            control_path="wireless",
            data_path="wireless",
            bridge=self.a,
            silence="window",
        )
        p["capture"]["rounds"] = 1
        p["rx"][0].update(profile=PROFILE, device=self.b)
        p.update(change)
        self.plan = publish(hub, body)
        self.stations = f"iq/plans/{self.plan['plan_version_id']}/stations"
        self.station = "iq/stations/" + self.plan["station_ids"][0]
        self.confirm = {
            "plan_hash": self.plan["plan_hash"],
            "management_confirmed": True,
        }

    def invalidate(self, mac, *, identity=False):
        with self.service.store.transaction(True) as cx:
            if identity:
                cx.execute(
                    "UPDATE device SET physical_id=? WHERE physical_id=?",
                    ("f" * 12, mac),
                )
            else:
                cx.execute(
                    "UPDATE device SET version=version+1 WHERE physical_id=?", (mac,)
                )


def test_radio_requires_local_explicit_management_then_position(hub):
    t = Wireless(hub)
    assert "CH11" in t.plan["blockers"][0] and not t.plan["hardware_verified"]
    assert t.plan["boards"][0]["roles"] == ["bridge"]
    page = checked(hub.get(t.stations))
    assert page["available"] and page["readout"] == "iqw1"
    assert page["bridge_device_id"] == t.a and page["bridge_device_name"] == "桥接板"
    assert page["items"][0]["rx"][0]["device_id"] == t.b
    assert not t.adapter.probes
    mobile = client(hub.app)
    invite = checked(
        hub.post("access/invitations", json={"kind": "client", "name": "phone"})
    )
    auth(mobile, invite["code"], "pair")
    rejected(
        mobile.post(t.station + "/prepare", headers=headers(uid()), json=t.confirm),
        403,
        "WRONG_SCOPE",
    )
    rejected(
        hub.post(
            t.station + "/prepare",
            headers=headers(uid()),
            json={"plan_hash": page["plan_hash"]},
        ),
        409,
        "IQ_MANAGEMENT_CONFIRM",
    )
    assert not t.adapter.probes
    confirmation = checked(t.prepare())
    assert confirmation["bridge_device_name"] == "桥接板"
    assert confirmation["preflight"]["bridge_mac"] == BRIDGE
    assert confirmation["preflight"]["physical_id"] == LEAF
    assert t.adapter.probes == [LEAF]
    for key, code in (
        ("management_confirmed", "IQ_MANAGEMENT_CONFIRM"),
        ("position_confirmed", "IQ_CONFIRM"),
    ):
        body = {
            **t.confirm,
            "confirmation_id": confirmation["confirmation_id"],
            "position_confirmed": True,
            key: False,
        }
        rejected(
            hub.post(t.station + "/start", headers=headers(uid()), json=body),
            409 if key == "management_confirmed" else 422,
            code,
        )
    assert t.adapter.probes == [LEAF] and not t.adapter.armed.is_set()


def test_no_visit_or_automatic_continuation(hub):
    t = Wireless(hub)
    url = t.station + "/visit"
    visit = checked(hub.get(url))
    assert len(visit["items"]) == 1
    for mode in ("manual", "batch"):
        rejected(
            hub.post(
                url + "/prepare",
                headers=headers(uid()),
                json={
                    "visit_hash": visit["visit_hash"],
                    "mode": mode,
                    "scope": "remaining",
                },
            ),
            409,
            "IQ_UNAVAILABLE",
        )
    assert not t.adapter.probes


@pytest.mark.parametrize(
    "change",
    [
        {"control_path": "wired"},
        {"data_path": "wired"},
        {"center_hz": 2412000000},
        {"capture": {"mode": "snapshot", "rounds": 2}},
        {"capture": {"mode": "snapshot", "interval": "minimum", "interval_us": 10}},
    ],
)
def test_unverified_combinations_remain_planning_only(hub, change):
    t = Wireless(hub, **change)
    page = checked(hub.get(t.stations))
    assert not page["available"] and page["readout"] is None
    rejected(t.prepare(), 409, "IQ_UNAVAILABLE")
    assert not t.adapter.probes


@pytest.mark.parametrize(
    "fault",
    ["wrong_bridge", "no_route", "wired", "legacy", "bridge_changed", "leaf_changed"],
)
def test_binding_checked_before_the_first_probe(hub, fault):
    change = (
        {"control_path": "wired", "data_path": "wired", "bridge": None}
        if fault == "wired"
        else {}
    )
    t = Wireless(hub, **change)
    if fault == "wrong_bridge":
        t.adapter.bridge_mac = lambda mac: "3" * 12
    elif fault == "no_route":
        t.adapter.bridge_mac = None
    elif fault == "legacy":
        t.adapter.route = None
    elif fault.endswith("_changed"):
        t.invalidate(BRIDGE if fault == "bridge_changed" else LEAF, identity=True)
    rejected(
        t.prepare(),
        409,
        "DEVICE_CHANGED" if fault.endswith("_changed") else "IQ_UNAVAILABLE",
    )
    assert not t.adapter.probes


@pytest.mark.parametrize(
    "field,value",
    [
        ("experimental", False),
        ("application", "iq"),
        ("readout", "iqb1"),
        ("bridge_mac", LEAF),
        ("bridge_boot_id", None),
        ("bridge_csi_elf", "d" * 64),
        ("order_verified", True),
        ("silence_verified", True),
    ],
)
def test_remote_preflight_requires_original_csi_identities(hub, field, value):
    t = Wireless(hub)
    t.adapter.changed[field] = value
    rejected(t.prepare(), 409, "IQ_PREFLIGHT")
    assert not t.adapter.armed.is_set()


@pytest.mark.parametrize(
    "key", [BRIDGE, LEAF, "bridge_boot_id", "bridge_iq_elf", "boot_id", "csi_elf"]
)
def test_confirmation_pins_both_versions_boots_and_images(hub, key):
    t = Wireless(hub)
    opts = t.options()
    if key in (BRIDGE, LEAF):
        t.invalidate(key)
    else:
        t.adapter.changed[key] = "e" * (64 if key.endswith("elf") else 16)
    rejected(t.start(opts), 409, "IQ_CONFIRM")
    assert not t.adapter.armed.is_set()


def _change_operator_and_return(hub):
    who = checked(hub.get("access/me"))
    other = checked(
        hub.post("operators", headers=headers(uid()), json={"display_name": "换班"})
    )
    for actor in (other["operator_id"], who["operator_id"]):
        who = checked(
            hub.put(
                "access/operator",
                headers=headers(uid(), who["version"]),
                json={"operator_id": actor},
            )
        )
        hub.headers["X-Operator-ID"] = actor


def test_operator_change_never_revives_preflight(hub):
    t = Wireless(hub)
    options = t.options()
    _change_operator_and_return(hub)
    rejected(t.start(options), 409, "IQ_CONFIRM")
    assert t.adapter.probes == [LEAF] and not t.adapter.armed.is_set()
    checked(t.prepare())
    assert t.adapter.probes == [LEAF, LEAF]


@pytest.mark.parametrize("change", [BRIDGE, LEAF, "stop", "operator"])
def test_live_dual_lease_and_incomplete_prefix(hub, change):
    t = Wireless(hub)
    t.adapter.fault = "hold"
    opts = t.options()
    op = checked(t.start(opts))
    url = "iq/runs/" + op["run_id"]
    try:
        assert t.adapter.armed.wait(5)
        assert checked(t.start(opts)) == op
        rejected(t.prepare(), 409, "IQ_BUSY")
        if change == "stop":
            row = checked(hub.get(url))
            checked(
                hub.post(url + "/stop", json={}, headers=headers(uid(), row["version"]))
            )
        elif change == "operator":
            _change_operator_and_return(hub)
        else:
            t.invalidate(change)
    finally:
        t.adapter.resume.set()
    row = t.result(url)
    assert row["state"] == ("interrupted" if change == "stop" else "incomplete")
    assert row["snapshot"]["bridge_device_id"] == t.a and row["device_id"] == t.b
    assert row["recovery"]["recovery"] == "isolated"
    assert not row["recovery"]["iqw1"][0]["released"]
    assert row["segments"][0]["metadata"]["byte_count"] == 160
    assert row["segments"][0]["error"] and not t.adapter.released
    assert not t.service.pool.submit(
        lambda: hasattr(t.service._reader, "lease")
    ).result(timeout=5)
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_INCOMPLETE")


def test_prefix_archive_failure_retains_journal(hub, monkeypatch):
    t = Wireless(hub)
    t.adapter.fault = "hold"

    def full(*args, **kwargs):
        assert kwargs["forced_error"]
        raise OSError("disk full")

    monkeypatch.setattr(iq_recording.archive, "save", full)
    url = "iq/runs/" + checked(t.start())["run_id"]
    try:
        assert t.adapter.armed.wait(5)
        t.invalidate(BRIDGE)
    finally:
        t.adapter.resume.set()
    row = t.result(url)
    assert row["state"] == "incomplete" and not row["segments"]
    assert row["recovery"]["recovery"] == "isolated" and not t.adapter.released
    assert row["recovery"]["iqw1"][0]["tag"] == "4" * 32
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_INCOMPLETE")


@pytest.mark.parametrize(
    "fault", ["", "release", "idle", "restore", "revoke_after_save", "empty"]
)
def test_requires_archive_release_identity_and_restore(hub, monkeypatch, fault):
    # Exercise the worker's archive handshake separately from the wire codec.
    t = Wireless(hub)
    t.adapter.fault = fault

    def archive(store, run, n, raw, meta, *, forced_error, journal):
        assert not forced_error and n == 1 and journal.run_id == run["run_id"]
        journal.acknowledge(raw)
        if fault == "revoke_after_save":
            t.invalidate(BRIDGE)

    monkeypatch.setattr(iq_recording.archive, "save", archive)
    row = t.result("iq/runs/" + checked(t.start())["run_id"])
    saved = row["recovery"]
    assert len(saved["iqw1"]) == 1 and "iqb1" not in saved
    if fault:
        assert row["state"] == "incomplete" and saved["recovery"] == "isolated"
        if fault == "revoke_after_save":
            assert not t.adapter.released
    else:
        assert row["state"] == "pending_review" and saved["recovery"] == "confirmed"
        assert t.adapter.released
    results = checked(hub.get("iq/records", params={"q": "桥接板"}))
    assert results["items"][0]["readout"] == "iqw1"
    assert results["items"][0]["bridge_device_name"] == "桥接板"
