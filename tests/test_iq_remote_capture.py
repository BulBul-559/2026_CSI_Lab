"""Recording + wireless protocol + database, with a simulated C5 bridge."""

import io

import pytest
from test_hub import hub as hub_fixture
from test_iq_remote import RemoteBench
from test_iq_remote_station import HZ, PROFILE, Wireless
from test_plans import checked

from csi_lab import iq_archive, objects
from csi_lab import iq_capture_remote as radio
from csi_lab.iq_capture import ApprovedProfile, CaptureAdapter
from csi_lab.iq_local import local_service
from csi_lab.signal.iq_h5 import read_package
from csi_lab.store import encode, one

hub = hub_fixture


class StationBench(RemoteBench):
    def expected_run(self):
        key = self.service.current[0]["run_id"]
        with self.service.store.transaction() as cx:
            intent = iq_archive.detail(cx, key)["recovery"]
            assert intent["recovery"] == "trigger_unconfirmed"
            assert (
                intent["receiver_boot"] == self.leaf.boot
                and intent["bridge_boot"] == self.bridge.boot
            )
            assert intent["iqw1"][0]["run_id"] == key
        return key.replace("-", "")

    def check_saved(self):
        store = self.service.store
        with store.transaction() as cx:
            run = iq_archive.detail(cx, self.service.current[0]["run_id"])
            pending = run["recovery"]
            assert pending["recovery"] == "release_unconfirmed"
            assert pending["iqw1"][0]["released"] is False
            assert pending["iqw1"][0]["wire"]["readback_verified"]
            row = one(
                cx,
                "SELECT a.* FROM iq_segment s JOIN asset a USING(asset_id) WHERE run_id=? AND s.error IS NULL",
                self.service.current[0]["run_id"],
            )
            assert row and objects.load(store, row) == self.leaf.raw


@pytest.fixture
def bench(hub, tmp_path, monkeypatch):
    r = StationBench(tmp_path, monkeypatch)
    r.service = hub.app.state.iq_recording
    path = tmp_path / "enroll.json"
    path.write_text(r.cfg.model_dump_json())
    modes = local_service(r.service.store, path)
    modes.transport.ports = r.ports
    modes.transport.open = r.open
    monkeypatch.setattr(
        radio,
        "ELFS",
        {
            "bridge_csi_elf": r.bridge.csi_elf,
            "bridge_iq_elf": r.bridge.iq_elf,
            "csi_elf": r.leaf.csi_elf,
            "iq_elf": r.leaf.iq_elf,
        },
    )
    monkeypatch.setattr(radio, "SERIALS", {"private-serial": 0})
    monkeypatch.setattr(radio, "sleep", r.sleep)
    r.profile = ApprovedProfile(
        physical_id=r.leaf.mac,
        profile=PROFILE,
        center_hz=HZ,
        order="IQ",
        iq_elf=r.leaf.iq_elf,
        readout="iqw1",
    )

    def adapter(p, recording=True):
        return CaptureAdapter(
            modes,
            [p],
            authorized=r.service.authorized,
            owns_lease=r.service.owns_lease,
            recording=recording,
        )

    r.adapter = adapter
    r.trial = Wireless(
        hub, bridge_mac=r.bridge.mac, leaf_mac=r.leaf.mac, adapter=adapter(r.profile)
    )
    try:
        yield r
    finally:
        modes.close()


def run(bench):
    t = bench.trial
    assert checked(t.c.get(t.stations))["available"]
    started = checked(t.start())
    url = "iq/runs/" + started["run_id"]
    return url, t.result(url)


def test_station_held_until_commit(hub, bench, tmp_path):
    url, row = run(bench)
    assert row["state"] == "pending_review", row["error"]
    assert bench.commands.count("WSNAP") == bench.commands.count("WFREE") == 1 and set(
        bench.opened
    ) == {"fake"}
    assert bench.leaf.running == bench.bridge.running == "csi"
    proof = row["recovery"]["iqw1"][0]
    assert proof["released"] and proof["identity_confirmed"]
    assert proof["wire"]["transfer"]["total_blocks"] == 2244
    data = hub.get(url + "/export?research=true")
    assert data.status_code == 200, data.text[:300]
    m, parts = read_package(io.BytesIO(data.content))
    assert m["recovery"] == row["recovery"] and parts[0][0] == bench.leaf.raw
    proof["wire"]["transfer"]["windows"][0]["valid"] = 0
    with bench.service.store.transaction(True) as cx:
        cx.execute(
            "UPDATE iq_run SET recovery=? WHERE run_id=?",
            (encode(row["recovery"]), row["run_id"]),
        )
    assert hub.get(url + "/export?research=true").status_code == 409


@pytest.mark.parametrize(
    "fault",
    [
        "WSNAP",
        "WFREE",
        "bridge_reset",
        "busy",
        "release_boot",
        "refuse_restore",
        "noend_persistent",
        "readback",
        "tag",
        "lost_ack",
    ],
)
def test_no_repeat_or_forced_restore(hub, bench, monkeypatch, fault):
    bench.fault = bench.blocks.fault = fault
    if fault == "readback":
        monkeypatch.setattr(objects, "load", lambda *_: b"wrong")
    if fault == "tag":
        save = iq_archive.save

        def corrupt(*args, **kwargs):
            kwargs["journal"].receipts[-1]["tag"] = "f" * 32
            return save(*args, **kwargs)

        monkeypatch.setattr(iq_archive, "save", corrupt)
    if fault == "lost_ack":
        from csi_lab.iq_capture_blocks import BlockJournal

        monkeypatch.setattr(BlockJournal, "acknowledge", lambda *_: None)
    url, row = run(bench)
    assert row["state"] == "incomplete" and row["error"]
    assert bench.commands.count("WSNAP") == 1 and bench.commands.count("WFREE") <= 1
    assert bench.leaf.running == "iq"
    if fault in ("readback", "tag", "lost_ack", "noend_persistent", "WSNAP"):
        assert "WFREE" not in bench.commands and bench.holding
    assert hub.get(url + "/export?research=true").status_code == 409


def test_private_profile_cannot_be_observed_or_promoted(bench, monkeypatch):
    assert not bench.adapter(bench.profile, False).choices()
    for prop in (
        {"order_verified": True},
        {"silence_verified": True},
        {"center_hz": 2412000000},
        {"readout": "standard"},
    ):
        with pytest.raises(ValueError):
            bench.adapter(bench.profile.model_copy(update=prop))
    monkeypatch.setitem(radio.ELFS, "bridge_csi_elf", "f" * 64)
    with pytest.raises(ValueError):
        bench.adapter(bench.profile)
    assert not bench.opened


def test_intent_failure_does_not_send_wsnap(bench, monkeypatch):
    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(bench.service, "_reserve_wireless", fail)
    _, row = run(bench)
    assert row["state"] == "incomplete" and "disk full" in row["error"]
    assert "WSNAP" not in bench.commands and "WFREE" not in bench.commands
