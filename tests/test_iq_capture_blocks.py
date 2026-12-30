"""IQB1 integration uses simulated UART and temporary storage only."""

import io
import sqlite3
from contextlib import closing

import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_capture import lab as lab_fixture
from test_iq_plans import experiment, publish
from test_iq_uart_blocks import Snapshot
from test_layouts import rejected
from test_plans import checked

from csi_lab import iq_archive, iq_capture
from csi_lab.hardware import iq_uart_blocks as wire
from csi_lab.iq_capture import CaptureError, local_adapter
from csi_lab.iq_capture_blocks import CSI_ELF, IQ_ELF, BlockJournal
from csi_lab.iq_modes import WiredBinding
from csi_lab.iq_plans import PROFILES
from csi_lab.signal.iq_h5 import read_package
from csi_lab.store import encode, one, uid

lab = lab_fixture
hub = hub_fixture
pytestmark = pytest.mark.parametrize("lab", ["S31"], indirect=True)


def enroll(lab, monkeypatch):
    local = lab.modes.transport
    lab.device.csi_elf = CSI_ELF
    lab.device.iq_elf = IQ_ELF
    local.boards[lab.mac] = local.boards[lab.mac].model_copy(
        update={"iq_reset": "uart_rts", "iq_elf": IQ_ELF, "csi_elf": CSI_ELF}
    )
    lab.modes.bindings[lab.mac] = WiredBinding("S31", CSI_ELF, IQ_ELF)
    lab.profile = PROFILES[wire.PROFILE]
    lab.profile_entry.update(profile=wire.PROFILE, iq_elf=IQ_ELF, readout="iqb1")
    lab.saved_profiles(lab.profile_entry)
    lab.adapter = local_adapter(
        lab.modes,
        lab.approvals,
        authorized=lambda: lab.permit,
        owns_lease=lambda: lab.lease,
        recording=True,
    )
    sim = Snapshot(lab)
    sim.attach(monkeypatch)
    return sim


def test_only_explicit_pinned_recordings(lab, monkeypatch):
    sim = enroll(lab, monkeypatch)
    entry = lab.profile_entry
    local = lab.modes.transport
    observe = local_adapter(lab.modes, lab.approvals, authorized=lambda: True)
    assert observe.choices() == []
    assert lab.adapter.choices() == [(lab.mac, wire.PROFILE, wire.CENTER)]
    for bad in (
        {"profile": "s31-iq8-20m-179456"},
        {"readout": "auto"},
        {"center_hz": 2412000000},
        {"order_verified": True},
        {"silence_verified": True},
        {"iq_elf": "f" * 64},
    ):
        lab.saved_profiles({**entry, **bad})
        with pytest.raises(ValueError):
            local_adapter(
                lab.modes, lab.approvals, authorized=lambda: True, recording=True
            )
    lab.saved_profiles({**entry, "readout": "standard"}, entry)
    with pytest.raises(ValueError):
        local_adapter(lab.modes, lab.approvals, authorized=lambda: True)
    lab.saved_profiles(entry)
    original = local.boards[lab.mac]
    for wrong in ({"csi_elf": "f" * 64}, {"bridge": True}, {"iq_reset": "software"}):
        local.boards[lab.mac] = original.model_copy(update=wrong)
        with pytest.raises(ValueError, match="IQB1"):
            local_adapter(
                lab.modes, lab.approvals, authorized=lambda: True, recording=True
            )
    local.boards[lab.mac] = original
    assert not lab.opened
    pre = lab.check()
    assert (
        pre["readout"] == "iqb1" and pre["experimental"] and not pre["order_verified"]
    )
    with pytest.raises(CaptureError, match="持久归档"):
        lab.adapter.capture(pre, lab.stop)
    assert not sim.cmds and set(lab.commands) == {"MINFO"}
    # Even the same paired ELF is not enough to enable IQB1 implicitly.
    lab.saved_profiles({k: v for k, v in entry.items() if k != "readout"})
    lab.adapter = local_adapter(
        lab.modes, lab.approvals, authorized=lambda: True, recording=True
    )
    assert "readout" not in lab.check()


@pytest.mark.parametrize(
    "fault",
    [
        "unstored",
        "wrong_copy",
        "close",
        "stop",
        "revoke",
        "lease",
        "idle",
        "release",
        "post_probe",
    ],
)
def test_ambiguous_snapshot_never_retriggers_or_restores(lab, monkeypatch, fault):
    sim = enroll(lab, monkeypatch)
    journal = BlockJournal("run", "item")
    with closing(
        lab.adapter.batch(lab.check(), lab.stop, 2, journal=journal)
    ) as stream:
        raw, meta = next(stream)
        assert sim.cmds["QBCAP"] == 1 and not sim.cmds["QBSAVE"]
        assert raw == sim.raw and meta["segment_tag"] == sim.tag
        if fault == "close":
            stream.close()
        else:
            if fault != "unstored":
                journal.acknowledge(b"" if fault == "wrong_copy" else raw)
            if fault == "stop":
                lab.stop.set()
            elif fault == "revoke":
                lab.permit = False
            elif fault == "lease":
                lab.lease = False
            elif fault == "idle":
                after = iq_capture.monotonic() + 13
                monkeypatch.setattr(iq_capture, "monotonic", lambda: after)
            elif fault == "release":
                sim.lost_release = True
            elif fault == "post_probe":
                lab.device.boots += 1
            with pytest.raises(CaptureError, match="IQB1") as caught:
                next(stream)
            assert not caught.value.raw
            assert caught.value.meta["recovery"] == "isolated"
    assert sim.cmds["QBCAP"] == 1 and not sim.cmds["QBQUIT"]
    assert sim.cmds["QBSAVE"] == int(fault in ("release", "post_probe"))
    assert lab.commands.count("MCOMMIT") == 1 and lab.device.running == "iq"
    assert "REC" not in lab.commands


@pytest.mark.parametrize("fault", ["unauthorized", "missing_ack"])
def test_check_before_trigger_or_preserve_ambiguous_trigger(lab, monkeypatch, fault):
    sim = enroll(lab, monkeypatch)

    def write(line):
        sent = sim.write(line)
        if line.startswith(b"QBINFO") and fault == "unauthorized":
            lab.permit = False
        if line.startswith(b"QBCAP") and fault == "missing_ack":
            sim.reply = b""
        return sent

    monkeypatch.setattr(lab, "write", write)
    journal = BlockJournal("run", "item")
    with pytest.raises(CaptureError) as caught:
        next(lab.adapter.batch(lab.check(), lab.stop, 2, journal=journal))
    assert caught.value.meta["trigger_requested"] == (fault == "missing_ack")
    assert sim.cmds["QBCAP"] == int(fault == "missing_ack")
    assert not (sim.cmds.keys() - {"QBINFO", "QBCAP"})
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1


def test_lease_loss_during_drain_returns_only_verified_prefix(lab, monkeypatch):
    sim = enroll(lab, monkeypatch)
    journal = BlockJournal("run", "item")

    def read(size):
        if sim.cmds["QBGET"] == 4:
            lab.permit = False
        return sim.read(size)

    monkeypatch.setattr(lab, "read", read)
    with pytest.raises(CaptureError) as caught:
        next(lab.adapter.batch(lab.check(), lab.stop, 1, journal=journal))
    assert caught.value.raw == sim.raw[: 3 * wire.BLOCK]
    assert journal.receipts[0]["confirmed_bytes"] == len(caught.value.raw)
    assert sim.cmds == {"QBINFO": 1, "QBCAP": 1, "QBGET": 4}
    assert lab.device.running == "iq"


def launch(hub, lab, service, rounds):
    service.adapter = lab.adapter
    with service.store.transaction(True) as cx:
        cx.execute("UPDATE device SET physical_id=? WHERE firmware_id=2", (lab.mac,))
        d = one(cx, "SELECT device_id FROM device WHERE firmware_id=2")
    body = experiment(hub)
    body["plan"].update(silence="window", center_hz=lab.center)
    body["plan"]["capture"]["rounds"] = rounds
    body["plan"]["rx"][0].update(device=d["device_id"], profile=lab.profile["id"])
    plan = publish(hub, body)
    base = "iq/stations/" + plan["station_ids"][0]
    confirmation = {"plan_hash": plan["plan_hash"]}
    token = checked(
        hub.post(base + "/prepare", headers=headers(uid()), json=confirmation)
    )
    assert (
        token["preflight"]["readout"] == "iqb1"
        and token["bytes_per_round"] == lab.profile["sample_count"] * 2
    )
    assert lab.commands == ["MINFO"]
    run = checked(
        hub.post(
            base + "/start",
            headers=headers(uid()),
            json={
                **confirmation,
                "confirmation_id": token["confirmation_id"],
                "position_confirmed": True,
            },
        )
    )
    service.pool.submit(lambda: None).result(timeout=45)
    url = "iq/runs/" + run["run_id"]
    return url, checked(hub.get(url))


def test_live_lease_checks_see_revocation_between_blocks(hub, lab, monkeypatch):
    sim = enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    probes = []

    def read(size):
        probes.append(service._reader.lease)
        if sim.cmds["QBGET"] == 4:
            with service.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE device SET version=version+1 WHERE physical_id=?",
                    (lab.mac,),
                )
        return sim.read(size)

    monkeypatch.setattr(lab, "read", read)
    _, saved = launch(hub, lab, service, 2)
    assert (
        saved["state"] == "incomplete" and saved["recovery"]["recovery"] == "isolated"
    )
    assert len(probes) == 4 and len(set(probes)) == 1
    assert not service.pool.submit(lambda: hasattr(service._reader, "lease")).result(
        timeout=5
    )
    assert saved["segments"][0]["metadata"]["byte_count"] == 3 * wire.BLOCK
    assert sim.cmds == {"QBINFO": 1, "QBCAP": 1, "QBGET": 4}
    assert lab.device.running == "iq"


def test_release_after_commit_then_recheck_wire_proof_on_export(hub, lab, monkeypatch):
    sim = enroll(lab, monkeypatch)
    sim.glitches = {(465, 1): 102, (730, 1): 237, (1007, 1): "crc"}
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease

    def write(line):
        if line.startswith(b"QBSAVE "):
            with service.store.transaction() as cx:
                row = one(
                    cx,
                    "SELECT s.error, a.relative_path FROM iq_segment s JOIN asset a USING(asset_id)",
                )
                assert (
                    not row["error"]
                    and (service.store.root / row["relative_path"]).read_bytes()
                    == sim.raw
                )
        return sim.write(line)

    monkeypatch.setattr(lab, "write", write)
    url, saved = launch(hub, lab, service, 1)
    assert saved["state"] == "pending_review", saved["error"]
    proof = saved["recovery"]["iqb1"][0]
    assert proof["retry_indices"] == [465, 730, 1007]
    assert proof["released"] and proof["identity_confirmed"]
    assert sim.cmds == {"QBINFO": 1, "QBCAP": 1, "QBGET": 1011, "QBSAVE": 1}
    assert lab.device.running == "csi" and saved["recovery"]["recovery"] == "confirmed"
    manifest, parts = read_package(
        io.BytesIO(hub.get(url + "/export?research=true").content)
    )
    assert manifest["recovery"]["iqb1"] == [proof] and parts[0][0] == sim.raw
    assert parts[0][1]["segment_id"] == proof["segment_id"]
    assert manifest["quality"]["1"]["recommendation"] == "review"
    proof["tag"] = "0" * 32
    with service.store.transaction(True) as cx:
        cx.execute(
            "UPDATE iq_run SET recovery=? WHERE run_id=?",
            (encode(saved["recovery"]), saved["run_id"]),
        )
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_EVIDENCE_MISMATCH")


def test_two_rounds_use_fresh_segment_ids_in_one_lease(hub, lab, monkeypatch):
    sim = enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    tags = []

    def write(line):
        sent = sim.write(line)
        if line.startswith(b"QBSAVE "):
            tags.append(sim.tag)
            sim.tag = None
        return sent

    monkeypatch.setattr(lab, "write", write)
    _, saved = launch(hub, lab, service, 2)
    assert saved["state"] == "pending_review", saved["error"]
    assert sim.cmds == {"QBINFO": 2, "QBCAP": 2, "QBGET": 2016, "QBSAVE": 2}
    assert lab.commands.count("MCOMMIT") == 2 and lab.device.running == "csi"
    proofs = saved["recovery"]["iqb1"]
    assert len(set(tags)) == 2 and [p["tag"] for p in proofs] == tags
    assert len({p["segment_id"] for p in proofs}) == 2
    assert [p["round"] for p in proofs] == [1, 2]


@pytest.mark.parametrize("fault", ["tag", "lost_release", "storage", "database"])
def test_archive_fault_keeps_only_one_segment_and_stops(hub, lab, monkeypatch, fault):
    sim = enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    if fault == "lost_release":
        sim.lost_release = True
    elif fault == "tag":
        sim.glitches = {(2, 1): "tag"}
    else:

        def fail(*args, **kwargs):
            if fault == "database":
                raise sqlite3.OperationalError("disk full")
            raise OSError("disk full")

        monkeypatch.setattr(iq_archive, "save", fail)
    url, saved = launch(hub, lab, service, 2)
    assert (
        saved["state"] == "incomplete" and saved["recovery"]["recovery"] == "isolated"
    )
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1
    assert sim.cmds["QBCAP"] == 1 and not sim.cmds["QBQUIT"]
    assert sim.cmds["QBSAVE"] == int(fault == "lost_release")
    assert len(saved["segments"]) == int(fault not in ("storage", "database"))
    if fault == "tag":
        assert saved["segments"][0]["metadata"]["byte_count"] == 2 * wire.BLOCK
        assert saved["segments"][0]["error"]
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_INCOMPLETE")
