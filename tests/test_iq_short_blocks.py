"""Three short S31 IQB1 rounds, a simulated serial link and an isolated Hub."""

import io
from copy import deepcopy

import pytest
from test_hub import hub as hub_fixture
from test_iq_capture import lab as lab_fixture
from test_iq_capture_blocks import launch
from test_iq_uart_blocks import Snapshot
from test_plans import checked

from csi_lab import iq_archive, objects
from csi_lab import iq_capture_blocks as blocks
from csi_lab.hardware import iq_uart_blocks as wire
from csi_lab.iq_capture import local_adapter
from csi_lab.iq_modes import WiredBinding
from csi_lab.iq_plans import PROFILES
from csi_lab.signal import iq_h5, iq_replay

lab = lab_fixture
hub = hub_fixture
pytestmark = pytest.mark.parametrize("lab", ["S31"], indirect=True)


def enroll(lab, monkeypatch, *, short=True):
    local = lab.modes.transport
    lab.device.csi_elf = blocks.CORE_CSI_ELF
    lab.device.iq_elf = blocks.DUAL_IQ_ELF
    local.boards[lab.mac] = local.boards[lab.mac].model_copy(
        update={
            "iq_reset": "software",
            "iq_elf": blocks.DUAL_IQ_ELF,
            "csi_elf": blocks.CORE_CSI_ELF,
        }
    )
    lab.modes.bindings[lab.mac] = WiredBinding(
        "S31", blocks.CORE_CSI_ELF, blocks.DUAL_IQ_ELF
    )
    lab.profile = PROFILES[wire.SHORT_PROFILE if short else wire.PROFILE]
    lab.profile_entry.update(
        profile=lab.profile["id"], iq_elf=blocks.DUAL_IQ_ELF, readout="iqb1"
    )
    lab.saved_profiles(lab.profile_entry)
    lab.adapter = local_adapter(
        lab.modes, lab.approvals, authorized=lambda: lab.permit, recording=True
    )
    sim = Snapshot(lab, short=short)
    sim.attach(monkeypatch)
    return sim


def test_only_exact_image_pair_supported(lab, monkeypatch):
    enroll(lab, monkeypatch)
    board = lab.modes.transport.boards[lab.mac]
    for change in (
        {"iq_reset": "uart_rts"},
        {"csi_elf": blocks.CSI_ELF},
        {"iq_elf": blocks.IQ_ELF},
        {"bridge": True},
    ):
        lab.modes.transport.boards[lab.mac] = board.model_copy(update=change)
        with pytest.raises(ValueError, match="IQB1"):
            local_adapter(
                lab.modes, lab.approvals, authorized=lambda: True, recording=True
            )
    lab.modes.transport.boards[lab.mac] = board
    for change in (
        {"readout": "standard"},
        {"center_hz": 2412000000},
        {"order_verified": True},
        {"silence_verified": True},
    ):
        lab.saved_profiles({**lab.profile_entry, **change})
        with pytest.raises(ValueError, match="IQB1"):
            local_adapter(
                lab.modes, lab.approvals, authorized=lambda: True, recording=True
            )
    lab.saved_profiles(
        lab.profile_entry, {**lab.profile_entry, "profile": wire.PROFILE}
    )
    assert (
        local_adapter(lab.modes, lab.approvals, authorized=lambda: True).choices() == []
    )
    assert (
        len(
            local_adapter(
                lab.modes, lab.approvals, authorized=lambda: True, recording=True
            ).choices()
        )
        == 2
    )
    assert not lab.opened


@pytest.mark.parametrize("short", [True, False])
def test_release_and_replay_full_batch(hub, lab, tmp_path, monkeypatch, short):
    sim = enroll(lab, monkeypatch, short=short)
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    rounds, count, size = (3, 22, 358912) if short else (1, 1008, 16515072)
    if short:
        sim.glitches = {(21, 1): 15, (21, 2): "crc"}

    def write(line):
        if line.startswith(b"QBCAP "):
            with service.store.transaction() as cx:
                run = iq_archive.result(cx, service.current[0]["run_id"])
                intent = run["recovery"]
                assert intent["recovery"] == "trigger_unconfirmed"
                assert len(intent["iqb1"]) == len(run["segments"]) + 1
                assert intent["iqb1"][-1]["tag"] == line.split()[2].decode()
                assert not intent["iqb1"][-1].get("trigger_requested")
                assert all(p["identity_confirmed"] for p in intent["iqb1"][:-1])
        if line.startswith(b"QBSAVE "):
            with service.store.transaction() as cx:
                run = iq_archive.result(cx, service.current[0]["run_id"])
                journal = run["recovery"]
                assert journal["recovery"] == "release_unconfirmed"
                assert len(journal["iqb1"]) == len(run["segments"]) == sim.cmds["QBCAP"]
                proof = journal["iqb1"][-1]
                assert proof["tag"] == sim.tag and not proof["released"]
                assert proof["sha256"] == run["segments"][-1]["metadata"]["sha256"]
                assert all(p["identity_confirmed"] for p in journal["iqb1"][:-1])
        sent = sim.write(line)
        if line.startswith(b"QBSAVE "):
            sim.tag = None
        return sent

    monkeypatch.setattr(lab, "write", write)
    url, row = launch(hub, lab, service, rounds)
    assert row["state"] == "pending_review", row["error"]
    assert lab.device.running == "csi" and lab.commands.count("MCOMMIT") == 2
    assert "REC" not in lab.commands and not sim.cmds["QBQUIT"]
    assert sim.cmds["QBCAP"] == sim.cmds["QBSAVE"] == rounds
    assert sim.cmds["QBGET"] == rounds * count + (2 if short else 0)
    proofs = row["recovery"]["iqb1"]
    assert all(
        p["identity_confirmed"]
        and p["released"]
        and p["confirmed_bytes"] == size
        and p["block_count"] == count
        for p in proofs
    )
    assert len({p["tag"] for p in proofs}) == rounds
    if short:
        assert proofs[0]["retry_indices"] == [21, 21]
        assert proofs[0]["crc_errors"] == proofs[0]["short_reads"] == 1
    path = tmp_path / "research.h5"
    data = hub.get(url + "/export?research=true")
    assert data.status_code == 200
    path.write_bytes(data.content)
    manifest, parts = iq_h5.read_package(io.BytesIO(data.content))
    report = iq_replay.describe(path)
    from tools.acceptance.iq_blocks_h5 import hub_report

    aggregate = hub_report(path)
    assert aggregate["bytes"] == rounds * size
    assert aggregate["timing"]["rx_us"]["n"] == rounds
    assert aggregate["blocks"] == rounds * count
    assert aggregate["retries"] == (2 if short else 0)
    assert aggregate["distinct_payloads"] == 1
    if short:
        inconsistent = deepcopy(manifest)
        inconsistent["recovery"]["iqb1"][0]["retry_indices"] = [22, 22]
        forged = tmp_path / "bad-retries.h5"
        iq_h5.write_package(forged, inconsistent, parts)
        with pytest.raises(ValueError):
            hub_report(forged)
    for i, (raw, meta) in enumerate(parts):
        assert raw == sim.raw and len(raw) == size
        assert meta["segment_id"] == proofs[i]["segment_id"]
        assert report["segments"][i]["sample_count"] == size // 2
        assert (
            checked(hub.get(url + f"/preview?round_no={i + 1}"))["sha256"]
            == proofs[i]["sha256"]
        )
    if short:
        for i, update in enumerate(
            (
                {"block_count": 1008},
                {"profile": wire.PROFILE},
                {"tag": proofs[2]["tag"]},
                {"confirmed_bytes": 22 * 16384},
                {"released": False},
                {"iq_elf": blocks.IQ_ELF},
                {"identity_confirmed": False},
                {"release_requested": False},
            )
        ):
            m = deepcopy(manifest)
            m["recovery"]["iqb1"][1].update(update)
            bad = tmp_path / f"changed-{i}.h5"
            iq_h5.write_package(bad, m, parts)
            with pytest.raises(ValueError):
                iq_replay.describe(bad)
        for i, update in enumerate(
            (
                {"recovery": "release_unconfirmed"},
                {"restored_boot_id": proofs[0]["boot"]},
                {"switch": "unchanged"},
                {"trigger_requested": False},
            )
        ):
            m = deepcopy(manifest)
            m["recovery"].update(update)
            bad = tmp_path / f"unconfirmed-{i}.h5"
            iq_h5.write_package(bad, m, parts)
            with pytest.raises(ValueError):
                iq_replay.describe(bad)
        m = deepcopy(manifest)
        m["sample_sync_verified"] = True
        bad = tmp_path / "false-sync.h5"
        iq_h5.write_package(bad, m, parts)
        with pytest.raises(ValueError):
            iq_replay.describe(bad)


def test_already_iq_needs_no_switch(hub, lab, tmp_path, monkeypatch):
    sim = enroll(lab, monkeypatch)
    lab.device.running = "iq"
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    url, row = launch(hub, lab, service, 1)
    assert row["state"] == "pending_review", row["error"]
    assert sim.cmds["QBCAP"] == sim.cmds["QBSAVE"] == 1
    assert "MCOMMIT" not in lab.commands
    path = tmp_path / "stay.h5"
    path.write_bytes(hub.get(url + "/export?research=true").content)
    assert iq_replay.describe(path)["segments"][0]["sample_count"] == 179456


def test_missing_second_trigger_intent_stops_before_second_capture(
    hub, lab, monkeypatch
):
    sim = enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    original = service._reserve_blocks

    def reserve(run, meta, proofs):
        if meta["round"] == 2:
            raise OSError("intent write failed")
        return original(run, meta, proofs)

    monkeypatch.setattr(service, "_reserve_blocks", reserve)
    url, row = launch(hub, lab, service, 3)
    assert row["state"] == "incomplete"
    assert sim.cmds["QBCAP"] == sim.cmds["QBSAVE"] == 1
    assert len(row["segments"]) == 1
    assert row["recovery"]["iqb1"][0]["identity_confirmed"]
    assert not row["recovery"]["iqb1"][1].get("trigger_requested")
    assert hub.get(url + "/export?research=true").status_code == 409


@pytest.mark.parametrize(
    "fault", ["ready", "receipt", "tail", "crc", "storage", "lease", "release"]
)
def test_short_stops_before_next_round(hub, lab, monkeypatch, fault):
    sim = enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    if fault == "tail":
        sim.glitches = {(21, n): 1 for n in (1, 2, 3)}
    elif fault == "crc":
        sim.spoof_crc = True
    elif fault == "storage":
        monkeypatch.setattr(objects, "load", lambda *_: b"changed")
    elif fault == "release":
        sim.lost_release = True

    def write(line):
        size = sim.write(line)
        if fault == "ready" and line.startswith(b"QBINFO"):
            sim.reply = sim.reply.replace(b"179456 16384 22", b"8257536 16384 1008")
        if fault == "receipt" and line.startswith(b"QBCAP"):
            sim.reply = sim.reply.replace(b"DATA 179456", b"DATA 8257536")
        if fault == "lease" and line.startswith(b"QBGET"):
            with service.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE device SET version=version+1 WHERE physical_id=?",
                    (lab.mac,),
                )
        return size

    monkeypatch.setattr(lab, "write", write)
    url, saved = launch(hub, lab, service, 3)
    assert (
        saved["state"] == "incomplete" and saved["recovery"]["recovery"] == "isolated"
    )
    assert sim.cmds["QBCAP"] == int(fault != "ready")
    assert sim.cmds["QBSAVE"] == int(fault == "release")
    assert (
        sim.cmds["QBQUIT"] == 0
        and lab.device.running == "iq"
        and lab.commands.count("MCOMMIT") == 1
    )
    if fault == "tail":
        assert (
            sim.blocks[21] == 3
            and saved["segments"][0]["metadata"]["byte_count"] == 21 * 16384
        )
    assert hub.get(url + "/export?research=true").status_code == 409
