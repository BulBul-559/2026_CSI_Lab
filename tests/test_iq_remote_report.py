"""Offline replay of one wireless-only trial. Files must not imply a wired twin."""

import json

import pytest
from test_iq_remote import RemoteBench

from tools.acceptance import iq_remote_report as audit


def change(folder, name, mutator):
    path = folder / name
    obj = json.loads(path.read_bytes())
    mutator(obj)
    path.write_text(json.dumps(obj), encoding="utf-8")


@pytest.mark.parametrize("fault", ["noend_first", "noend_full"])
def test_missing_end_requires_closed_subwindows(tmp_path, monkeypatch, fault):
    lab = RemoteBench(tmp_path, monkeypatch, fault=fault)
    report = lab.run()
    assert report["success"]
    stats = audit.inspect(lab.out)["transfer"]
    assert stats["missing_end_receipts"] == 1
    assert stats["repair_blocks"] == 16
    assert stats["requests"] == 143
    assert stats["missing_responses"] == (15 if fault == "noend_first" else 0)

    # Even all valid D frames in the last repair do not imply an E receipt.
    def lose_receipt(x):
        x["transfer"]["windows"][100]["state"] = "NOEND"

    for name in ("before-release.json", "after-release.json", "result.json"):
        change(lab.out, name, lose_receipt)
    assert audit.inspect(lab.out)["error"] == "PAYLOAD"


@pytest.mark.parametrize("fault", ["", "challenge", "repair", "loss", "last"])
def test_verified_remote_snapshot(tmp_path, monkeypatch, capsys, fault):
    lab = RemoteBench(tmp_path, monkeypatch, fault=fault)
    report = lab.run()
    assert report["success"]
    original = {p.name: p.read_bytes() for p in lab.out.iterdir()}
    assert audit.main([str(lab.out)]) == 0
    summary = capsys.readouterr().out
    result = json.loads(summary)["results"][0]
    assert result["passed"] and result["released"] and result["restored"]
    assert not result["sample_sync_verified"] and not result["silence_verified"]
    assert result["transfer"]["confirmed_bytes"] == 358912
    assert report["plan"]["leaf"] not in summary and str(tmp_path) not in summary
    assert {p.name: p.read_bytes() for p in lab.out.iterdir()} == original


@pytest.mark.parametrize(
    ("name", "mutation"),
    [
        ("reservation.json", lambda x: x.update(run_id="0" * 32)),
        ("before-snapshot.json", lambda x: x.update(stage="snapshot")),
        ("before-release.json", lambda x: x.update(released=True)),
        ("after-release.json", lambda x: x.update(restored=True)),
        ("result.json", lambda x: x.update(success=1)),
        ("result.json", lambda x: x.update(elapsed_s=140)),
        ("result.json", lambda x: x["plan"].update(silence_verified=True)),
        ("result.json", lambda x: x["plan"].update(channel=6)),
        ("result.json", lambda x: x["bridge_after"].update(boot="a" * 16)),
        ("result.json", lambda x: x["capture"].update(signature=False)),
        ("result.json", lambda x: x["status_before"].update(crc32="0" * 8)),
        ("result.json", lambda x: x["transfer"]["windows"][0].update(valid=0)),
        ("result.json", lambda x: x["transfer"].update(segment_tag="0" * 32)),
        ("result.json", lambda x: x.update(release_ack=False)),
        ("result.json", lambda x: x["recovery"].update(status="unknown")),
        ("result.json", lambda x: x.update(recovery_deferred=True)),
    ],
)
def test_remote_evidence_inconsistencies(tmp_path, monkeypatch, name, mutation):
    lab = RemoteBench(tmp_path, monkeypatch)
    assert lab.run()["success"]
    change(lab.out, name, mutation)
    assert not audit.inspect(lab.out)["passed"]


def test_remote_wireless_file_is_indispensable(tmp_path, monkeypatch):
    lab = RemoteBench(tmp_path, monkeypatch)
    assert lab.run()["success"]
    path = lab.out / "wireless.iq8"
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 128]))
    assert audit.inspect(lab.out)["error"] == "PAYLOAD"
    path.write_bytes(raw)
    (lab.out / "wireless.partial").write_bytes(raw[:16])
    assert audit.inspect(lab.out)["error"] == "PAYLOAD"
