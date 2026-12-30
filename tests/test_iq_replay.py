"""Replay from standalone local H5 files. All hardware and Hub clients are doubles."""

import hashlib
import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
import pytest
from test_hub import hub as hub_fixture
from test_iq_blocks_h5 import lab as lab_fixture
from test_iq_blocks_h5 import trial as trial_fixture
from test_iq_capture_blocks import enroll, launch
from test_iq_frame_view import _mixed
from test_iq_pair_view import _round
from test_iq_recording import Trial, checked, headers, uid

from csi_lab.signal import iq, iq_h5, iq_replay
from tools.acceptance import iq_blocks_h5

hub = hub_fixture
lab = lab_fixture
trial = trial_fixture
RAW = b"\x80\x01\x7f\xf8" * 32
AXIS = {"rate_hz": 20_000_000, "order": "QI", "center_hz": 2_462_000_000}


def _report(path):
    before = path.read_bytes()
    result = iq_replay.describe(path)
    assert path.read_bytes() == before
    assert result["schema"] == "iq-h5/1"
    assert result["sha256"] == hashlib.sha256(before).hexdigest()
    assert iq_replay.file_digest(path) == result["sha256"]
    assert not result["sample_sync_verified"] and not result["absolute_time_verified"]
    assert path.name not in json.dumps(result, ensure_ascii=False, allow_nan=False)
    return result


def _check_plot(path, report, index, raw):
    data = iq_replay.preview(path, index, expected_sha256=report["sha256"])
    segment = report["segments"][index]
    assert data["verified"] and data["order_verified"] == segment["order_verified"]
    assert data["center_hz"] == segment["center_hz"]
    assert data["sha256"] == hashlib.sha256(raw).hexdigest()
    assert data["sample_count"] == segment["sample_count"] == len(raw) // 2
    assert all(data["quality"][k] == v for k, v in segment["quality"].items())
    assert (
        data["waveform"]
        == iq.preview(raw, segment["rate_hz"], segment["order"])["waveform"]
    )


def test_mixed_only_needs_export_and_preserves_native_event_positions(tmp_path):
    staging = tmp_path / "stage"
    staging.mkdir()
    base = _mixed(staging)
    path = tmp_path / "independent.h5"
    path.write_bytes(base.with_suffix(".h5").read_bytes())
    m, parts = iq_h5.read_package(path)
    report = _report(path)
    assert report["source"] == "iq-anchor-dual-bench"
    assert report["same_event_verified"] and not report["relative_fit_supported"]
    assert report["purpose"] == "research" and report["state"] == "unreviewed"
    assert [s["model"] for s in report["segments"]] == ["S31", "C5"]
    assert [s["receiver"] for s in report["segments"]] == [1, 2]
    for i, s in enumerate(report["segments"]):
        assert s["location_code"] is None and s["planned_xyz_m"] is None
        assert s["order"] == ("QI" if i else "IQ") and not s["order_verified"]
        assert [e["id"] for e in s["events"]] == ["A", "D1", "V", "D2", "B"]
        assert s["events"][1]["first"] == 40000 + i * 13
        assert s["events"][1]["role"] == "target"
        assert s["events"][1]["slot_id"] == 1
        raw = next(raw for raw, meta in parts if meta["item_id"] == m["plan"]["rx"][i])
        _check_plot(path, report, i, raw)
    for private in [*m["plan"]["rx"], m["run_id"], m["plan"]["tx"], m["plan_hash"]]:
        assert private not in json.dumps(report)
    target = m["events"][str(m["round_no"])][2]
    target["received"][m["plan"]["rx"][1]]["first"] += 1
    bad = tmp_path / "wrong-frame.h5"
    iq_h5.write_package(bad, m, parts)
    with pytest.raises(ValueError):
        iq_replay.describe(bad)


def test_short_dual_and_corruption_in_unselected_lane(tmp_path):
    base = _round(tmp_path / "source")
    path = base.with_suffix(".h5")
    data = _report(path)
    assert data["relative_fit_supported"] and data["same_event_verified"]
    assert [s["sample_count"] for s in data["segments"]] == [163840] * 2
    m, parts = iq_h5.read_package(path)
    peer = m["plan"]["rx"][1]
    segment = next(s for _, s in parts if s["item_id"] == peer)
    with h5py.File(path, "r+") as h:
        h[
            f"packages/{m['package_id']}/items/{peer}/rounds/{segment['round_id']}/segments/1/raw"
        ][0, 0] ^= 1
    new_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        iq_replay.preview(path, 0, expected_sha256=new_sha)
    with pytest.raises(ValueError):
        iq_replay.describe(path)


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_long_snapshot_from_simulated_s31_frozen_buffer(trial, tmp_path):
    path = tmp_path / "long.h5"
    iq_blocks_h5.archive(trial, write=path)
    report = _report(path)
    assert report["source"] == "s31-iqb1-bench"
    (item,) = report["segments"]
    assert item["model"] == "S31" and not item["order_verified"]
    assert item["sample_count"] == 8_257_536 and item["duration_ms"] == pytest.approx(
        412.8768
    )
    _check_plot(path, report, 0, (trial / "capture.iq8").read_bytes())


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_hub_iqb1_requires_matching_release_proof(hub, lab, tmp_path, monkeypatch):
    enroll(lab, monkeypatch)
    service = hub.app.state.iq_recording
    lab.adapter.authorized = service.authorized
    lab.adapter.owns_lease = service.owns_lease
    url, row = launch(hub, lab, service, 1)
    assert row["state"] == "pending_review"
    path = tmp_path / "listen-blocks.h5"
    path.write_bytes(hub.get(url + "/export?research=true").content)
    report = _report(path)
    assert (
        report["source"] == "listen"
        and report["segments"][0]["sample_count"] == 8_257_536
    )
    m, parts = iq_h5.read_package(path)
    m["recovery"]["iqb1"][0]["released"] = False
    bad = tmp_path / "changed.h5"
    iq_h5.write_package(bad, m, parts)
    with pytest.raises(ValueError):
        iq_replay.describe(bad)


def test_multiround_listener_checks_each_receipt_and_review(hub, tmp_path):
    # The test client and in-memory adapter create a real multi-round Hub export.
    t = Trial(hub)
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    assert row["state"] == "pending_review"
    checked(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted", "note": "复核通过"},
        )
    )
    path = tmp_path / "accepted.h5"
    path.write_bytes(hub.get(url + "/export").content)
    d = _report(path)
    assert d["state"] == "accepted" and d["purpose"] == "reviewed_snapshot"
    assert d["reviews"][0]["note"] == "复核通过" and d["reviews"][0]["created_at"]
    assert [s["round_id"] for s in d["segments"]] == ["1", "2", "3"]
    for i, s in enumerate(d["segments"]):
        assert s["receiver"] == 1 and s["location_code"] == "U0"
        assert s["planned_xyz_m"] == [0, 2, 1] and s["events"] == []
        _check_plot(path, d, i, t.adapter.acquired[i])
    m, parts = iq_h5.read_package(path)
    m["reviews"][0]["decision"] = "rejected"
    iq_h5.write_package(tmp_path / "forged.h5", m, parts)
    with pytest.raises(ValueError):
        iq_replay.describe(tmp_path / "forged.h5")
    m["reviews"][0]["decision"] = "accepted"
    parts[2][1]["board_receipt"]["round"] = 1
    iq_h5.write_package(tmp_path / "bad-receipt.h5", m, parts)
    with pytest.raises(ValueError):
        iq_replay.describe(tmp_path / "bad-receipt.h5")


def test_explicit_gaps_keep_distinct_segments_and_no_implicit_calibration(tmp_path):
    path = tmp_path / "segments.h5"
    base = {
        **AXIS,
        "item_id": "r1",
        "round_id": "a",
        "order_verified": True,
        "gaps": [[64, 72]],
    }
    iq_h5.write_package(
        path,
        {"package_id": "p", "source": "scheduled"},
        [
            (RAW, {**base, "segment_id": "x"}),
            (
                RAW[::-1],
                {**base, "segment_id": "y", "first_sample": 72, "valid_range": [1, 55]},
            ),
        ],
    )
    report = _report(path)
    last = report["segments"][1]
    assert last["first_sample"] == 72 and last["gaps"] == [[64, 72]]
    assert last["valid_range"] == [1, 55] and not last["order_verified"]
    _check_plot(path, report, 1, RAW[::-1])


def test_file_digest_does_not_open_hdf5(tmp_path):
    path = tmp_path / "parse-later.h5"
    path.write_bytes(RAW)
    assert iq_replay.file_digest(path) == hashlib.sha256(RAW).hexdigest()
    with pytest.raises(ValueError):
        iq_replay.describe(path)
    # Some Windows runners cannot create filesystem hard links. Simulate
    # the link count of a second name without requiring that privilege.
    info = list(path.stat())
    info[stat.ST_NLINK] = 2
    with (
        patch.object(Path, "stat", return_value=os.stat_result(info)),
        pytest.raises(ValueError),
    ):
        iq_replay.file_digest(path)


def test_file_binding_invalid_selection_and_bounded_size(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.hdf5"
    iq_h5.write_capture(path, RAW, **AXIS)
    data = _report(path)
    assert data["segments"][0]["model"] is None and not data["same_event_verified"]
    for index in [-1, 1, True, "1"]:
        with pytest.raises(ValueError):
            iq_replay.preview(path, index, expected_sha256=data["sha256"])
    for wrong in [tmp_path, Path("relative.h5"), tmp_path / "other.bin"]:
        with pytest.raises(ValueError):
            iq_replay.describe(wrong)
    with pytest.raises(FileNotFoundError):
        iq_replay.describe(tmp_path / "missing.h5")
    replacement = tmp_path / "other.h5"
    iq_h5.write_capture(replacement, RAW[::-1], **AXIS)
    path.write_bytes(replacement.read_bytes())
    with pytest.raises(ValueError):
        iq_replay.preview(path, 0, expected_sha256=data["sha256"])
    with pytest.raises(ValueError):
        iq_replay.describe(path, expected_sha256=data["sha256"])
    monkeypatch.setattr(iq_replay, "MAX_FILE_BYTES", path.stat().st_size - 1)
    with pytest.raises(ValueError):
        iq_replay.describe(path)


@pytest.mark.parametrize(
    "bad",
    ["external", "soft", "hard", "virtual", "storage", "filter", "empty", "oversize"],
)
def test_reject_unsafe_layout_before_sample_read(tmp_path, bad, monkeypatch):
    path = tmp_path / "mount.h5"
    iq_h5.write_capture(path, RAW, **AXIS)
    with h5py.File(path, "r+") as file:
        group = file["packages/1/items/1/rounds/1/segments/1"]
        if bad == "external":
            group["ignored"] = h5py.ExternalLink("any.h5", "/data")
        elif bad == "soft":
            group["ignored"] = h5py.SoftLink(group.name + "/raw")
        elif bad == "hard":
            group["ignored"] = group["raw"]
        else:
            del group["raw"]
            if bad == "virtual":
                layout = h5py.VirtualLayout(shape=(64, 2), dtype=np.int8)
                layout[:] = h5py.VirtualSource("any.h5", "/data", shape=(64, 2))
                group.create_virtual_dataset("raw", layout)
            elif bad == "storage":
                group.create_dataset(
                    "raw", shape=(64, 2), dtype=np.int8, external=[("any.iq8", 0, 128)]
                )
            elif bad == "filter":
                group.create_dataset(
                    "raw",
                    data=np.frombuffer(RAW, np.int8).reshape(-1, 2),
                    compression="gzip",
                )
            else:
                group.create_dataset(
                    "raw",
                    shape=(iq.MAX_SNAPSHOT_BYTES if bad == "oversize" else 0, 2),
                    dtype=np.int8,
                )
    monkeypatch.setattr(
        iq_h5, "read_package", lambda *_: pytest.fail("layout check bypassed")
    )
    with pytest.raises(ValueError):
        iq_replay.describe(path)
