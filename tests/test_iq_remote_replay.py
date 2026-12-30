"""Check exported IQW1 station snapshots offline, including the bound radio journal."""

import json
from copy import deepcopy

import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_remote_capture import bench as bench_fixture
from test_iq_remote_capture import run
from test_plans import checked

from csi_lab import iq_recording
from csi_lab.signal import iq_h5, iq_replay
from csi_lab.store import uid

hub = hub_fixture
bench = bench_fixture


def _export(hub, url, path):
    response = hub.get(url)
    assert response.status_code == 200, response.text[:300]
    path.write_bytes(response.content)
    return path


def test_replay_repaired_iqw1_before_and_after_review(hub, bench, tmp_path):
    bench.fault = bench.blocks.fault = "noend_first"
    url, row = run(bench)
    assert row["state"] == "pending_review", row["error"]
    assert checked(hub.get("iq/records"))["items"][0]["valid_rounds"] == 1
    proof = row["recovery"]["iqw1"][0]
    elapsed = proof["wire"]["transfer"]["duration_ms"]
    path = _export(hub, url + "/export?research=true", tmp_path / "pending.h5")
    result = iq_replay.describe(path)
    assert result["source"] == "listen" and result["state"] == "pending_review"
    assert result["remote"] == {
        "total_blocks": 2244,
        "repair_blocks": 16,
        "duration_ms": elapsed,
    }
    assert not result["same_event_verified"] and not result["sample_sync_verified"]
    (segment,) = result["segments"]
    assert segment["model"] == "C5" and not segment["order_verified"]
    assert segment["location_code"] == "U0" and segment["planned_xyz_m"] == [0, 2, 1]
    assert segment["sample_count"] == 179456 and not segment["events"]
    assert all(
        value not in json.dumps(result)
        for value in (
            bench.bridge.mac,
            bench.leaf.mac,
            proof["tag"],
            "windows",
            "bridge_boot_id",
        )
    )
    preview = iq_replay.preview(path, 0, expected_sha256=result["sha256"])
    assert preview["verified"] and preview["sha256"] == proof["sha256"]

    checked(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted", "note": "人工通过"},
        )
    )
    accepted = _export(hub, url + "/export", tmp_path / "reviewed.h5")
    review = iq_replay.describe(accepted)
    assert review["state"] == "accepted" and review["purpose"] == "reviewed_snapshot"
    assert review["reviews"][0]["note"] == "人工通过"
    assert review["remote"] == result["remote"]


@pytest.mark.parametrize("fault", ["WFREE", "refuse_restore", "worker", "restart"])
def test_release_checkpoint_is_not_a_playable_round(hub, bench, fault):
    if fault in ("worker", "restart"):
        saved = bench.check_saved

        def interrupt():
            saved()
            if fault == "restart":
                with bench.service.store.transaction(True) as cx:
                    iq_recording.recover(cx)
            # No transport-level exception handler can provide later evidence.
            raise LookupError("simulated termination after archive checkpoint")

        bench.check_saved = interrupt
    else:
        bench.fault = bench.blocks.fault = fault
    url, row = run(bench)
    assert row["state"] == ("interrupted" if fault == "restart" else "incomplete")
    assert row["segments"][0]["error"] is None
    journal = row["recovery"]
    assert journal["iqw1"][0]["wire"]["readback_verified"]
    if fault in ("worker", "restart"):
        assert journal["recovery"] == "release_unconfirmed"
    assert bench.commands.count("WFREE") == 1
    assert checked(hub.get("iq/records"))["items"][0]["valid_rounds"] == 0
    assert hub.get(url + "/preview").status_code == 409
    assert hub.get(url + "/export?research=true").status_code == 409


def test_replay_rechecks_iqw1_provenance_with_intact_iq_bytes(hub, bench, tmp_path):
    url, row = run(bench)
    assert row["state"] == "pending_review", row["error"]
    original = _export(hub, url + "/export?research=true", tmp_path / "source.h5")
    package = iq_h5.read_package(original)
    assert iq_replay.describe(original)["remote"]["repair_blocks"] == 0
    for i, change in enumerate(
        (
            lambda m, s, p: p.update(released=False),
            lambda m, s, p: p.update(identity_confirmed=False),
            lambda m, s, p: p["wire"]["transfer"]["windows"][0].update(valid=0),
            lambda m, s, p: p["wire"]["status_after"].update(crc32="00000000"),
            lambda m, s, p: m["snapshot"]["preflight"].update(bridge_boot_id="f" * 16),
            lambda m, s, p: m["snapshot"]["plan"]["capture"].update(mode="stream"),
            lambda m, s, p: m["snapshot"]["plan"]["capture"].update(interval="minimum"),
            lambda m, s, p: m["snapshot"]["plan"]["capture"].update(interval_us=500),
            lambda m, s, p: m["snapshot"]["plan"]["sync"].update(required="aligned"),
            lambda m, s, p: m["snapshot"]["plan"]["sync"].update(leader=m["device_id"]),
            lambda m, s, p: m["recovery"].update(restored_boot_id=s["boot_id"]),
            lambda m, s, p: s.update(readout="standard"),
            lambda m, s, p: s.update(receipt="DATA 179456 00000000"),
            lambda m, s, p: m.update(remote={"transfer": {"total_blocks": 2244}}),
            lambda m, s, p: m.update(sync="aligned"),
            lambda m, s, p: m["quality"]["1"].update(sync="aligned"),
            lambda m, s, p: m.update(silence_verified=True),
            lambda m, s, p: m.update(same_event_verified=True),
            lambda m, s, p: m.update(relative_fit_supported=True),
            lambda m, s, p: m.update(sample_sync_verified=True),
            lambda m, s, p: m.update(absolute_time_verified=True),
            lambda m, s, p: m["events"]["1"].append({"role": "marker"}),
            lambda m, s, p: m.update(bs=[m["device_id"]]),
            lambda m, s, p: s.update(bridge_mac=s["physical_id"]),
            lambda m, s, p: m.pop("snapshot"),
            lambda m, s, p: m.pop("recovery"),
        )
    ):
        m, parts = deepcopy(package)
        change(m, parts[0][1]["board_receipt"], m["recovery"]["iqw1"][0])
        path = tmp_path / f"changed-{i}.h5"
        iq_h5.write_package(path, m, parts)
        with pytest.raises(ValueError):
            iq_replay.describe(path)
        with pytest.raises(ValueError):
            iq_replay.preview(path, 0, expected_sha256=iq_replay.file_digest(path))
