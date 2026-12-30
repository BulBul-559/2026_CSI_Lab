"""Synthetic wireless journals, never connected to a Hub, radio or serial port."""

import json
import os

import pytest
from test_iq_remote import RemoteBench

from csi_lab.signal import iq_h5, iq_replay
from tools.acceptance import iq_remote_export as export


@pytest.fixture
def trial(tmp_path, monkeypatch):
    lab = RemoteBench(tmp_path, monkeypatch, fault="repair")
    assert lab.run()["success"]
    return lab.out


def test_passive_export_and_independent_replay(trial, tmp_path, capsys):
    original = {p.name: p.read_bytes() for p in trial.iterdir()}
    report = json.loads(original["result.json"])
    target = tmp_path / "study.h5"
    args = [str(trial), "--order", "QI"]
    assert export.main(args) == 0
    assert json.loads(capsys.readouterr().out)["h5_roundtrip"]
    assert not target.exists()
    assert export.main([*args, "--write", str(target)]) == 0
    output = capsys.readouterr().out
    summary = json.loads(output)
    saved = target.read_bytes()
    assert export.main([*args, "--verify", str(target)]) == 0
    assert json.loads(capsys.readouterr().out) == summary
    assert target.read_bytes() == saved
    assert {p.name: p.read_bytes() for p in trial.iterdir()} == original
    for private in (
        str(tmp_path),
        report["run_id"],
        report["plan"]["leaf"],
        report["plan"]["via"],
        report["guard_epoch_sha256"],
    ):
        assert private not in output and private.encode() not in saved
    raw, meta = iq_h5.read_capture(target)
    assert raw == original["wireless.iq8"]
    assert len(raw) == 358912
    assert meta["valid_range"] == [0, 179456] and meta["first_sample"] == 0
    assert meta["events"] == meta["reviews"] == meta["gaps"] == meta["bs"] == []
    assert meta["purpose"] == "research" and meta["review_status"] == "unreviewed"
    assert meta["sync"] == "unknown" and meta["order"] == "QI"
    assert meta["remote"]["released"] and meta["remote"]["restored"]
    assert meta["remote"]["management_traffic"]
    assert (
        meta["remote"]["status_before_crc32"]
        == meta["remote"]["status_after_crc32"]
        == meta["crc32"]
    )
    assert meta["remote"]["transfer"]["repair_blocks"] > 0
    assert not {"wire", "board_receipt", "state", "snapshot"}.intersection(meta)
    for key in (
        "silence_verified",
        "order_verified",
        "same_event_verified",
        "trigger_verified",
        "sample_sync_verified",
        "absolute_time_verified",
    ):
        assert meta[key] is summary[key] is False
    catalog = iq_replay.describe(target, expected_sha256=summary["h5_sha256"])
    assert catalog["source"] == "listen" and catalog["purpose"] == "research"
    assert catalog["state"] == "unreviewed" and not catalog["same_event_verified"]
    assert catalog["remote"] == {
        key: meta["remote"]["transfer"][key]
        for key in ("total_blocks", "repair_blocks", "duration_ms")
    }
    assert len(catalog["segments"]) == 1
    segment = catalog["segments"][0]
    assert segment["model"] == "C5"
    assert segment["sample_count"] == 179456 and segment["rate_hz"] == 20_000_000
    assert segment["center_hz"] == 2462000000 and not segment["order_verified"]
    preview = iq_replay.preview(target, 0, expected_sha256=catalog["sha256"])
    assert preview["verified"] and not preview["order_verified"]


def test_cli_requires_order_and_never_overwrites(trial, tmp_path):
    target = tmp_path / "existing.h5"
    target.write_bytes(b"saved")
    with pytest.raises(SystemExit):
        export.main([str(trial), "--write", str(target)])
    with pytest.raises(ValueError):
        export.archive(trial, order="unknown")
    with pytest.raises(ValueError):
        export.archive(trial, order="IQ", write=target, verify=target)
    with pytest.raises(FileExistsError):
        export.archive(trial, order="IQ", write=target)
    assert target.read_bytes() == b"saved"


@pytest.mark.parametrize(
    "file", ["wireless.partial", "wireless.iq8", "before-release.json", "result.json"]
)
def test_reject_failed_incomplete_or_changed_trial(trial, tmp_path, file):
    target = tmp_path / "discard.h5"
    path = trial / file
    if file == "wireless.partial":
        path.write_bytes(b"tail")
    elif file == "wireless.iq8":
        raw = path.read_bytes()
        path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    else:
        data = json.loads(path.read_bytes())
        data["success"] = file != "result.json"
        path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        export.archive(trial, order="IQ", write=target)
    assert not target.exists()


@pytest.mark.parametrize("name", ["wireless.iq8", "reservation.json"])
def test_reject_even_an_identical_copy_after_inspection(
    trial, tmp_path, monkeypatch, name
):
    target = tmp_path / "study.h5"
    inspect = export.iq_remote_report.inspect

    def replace(folder):
        result = inspect(folder)
        assert result["passed"]
        path = folder / name
        copy = tmp_path / "same"
        copy.write_bytes(path.read_bytes())
        os.replace(copy, path)
        return result

    monkeypatch.setattr(export.iq_remote_report, "inspect", replace)
    with pytest.raises(ValueError, match="已变化"):
        export.archive(trial, order="QI", write=target)
    assert not target.exists()


def test_reject_relabelled_h5_and_wrong_order(trial, tmp_path):
    target = tmp_path / "study.h5"
    export.archive(trial, order="IQ", write=target)
    with pytest.raises(ValueError, match="复读"):
        export.archive(trial, order="QI", verify=target)
    manifest, parts = iq_h5.read_package(target)
    manifest["silence_verified"] = 0
    relabelled = tmp_path / "label.h5"
    iq_h5.write_package(relabelled, manifest, parts)
    with pytest.raises(ValueError, match="IQ H5 文件不完整"):
        export.archive(trial, order="IQ", verify=relabelled)
    assert iq_h5.read_capture(relabelled)[0] == (trial / "wireless.iq8").read_bytes()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total_blocks", 2243),
        ("repair_blocks", -1),
        ("repair_blocks", True),
        ("duration_ms", 50000),
        ("confirmed_bytes", 251040),
    ],
)
def test_replay_rejects_inconsistent_wireless_metadata(trial, tmp_path, field, value):
    target = tmp_path / "study.h5"
    export.archive(trial, order="IQ", write=target)
    manifest, parts = iq_h5.read_package(target)
    manifest["remote"]["transfer"][field] = value
    altered = tmp_path / "changed.h5"
    iq_h5.write_package(altered, manifest, parts)
    with pytest.raises(ValueError):
        iq_replay.describe(altered)
    with pytest.raises(ValueError):
        iq_replay.preview(altered, 0, expected_sha256=iq_replay.file_digest(altered))
