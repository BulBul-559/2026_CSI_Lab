"""Offline audits of generated dual-slot attempts. All input is synthetic."""

import json
import shutil

import pytest
from test_iq_capture import lab as lab_fixture
from test_iq_wired_bench import manifest, plan

from tools.acceptance.iq_report import summarize
from tools.acceptance.iq_wired import dual_execute

lab = lab_fixture


def run(lab, path, name, *, capture=True, elapsed=None, cold=None):
    manifest(lab, path)
    selected = plan(lab, path, capture=capture)
    root = path / name
    dual_execute(lab.modes.transport, selected, lab.device.boot, root)
    if elapsed is not None or cold is not None:
        (root / "timing.json").write_text(
            json.dumps({"elapsed_s": elapsed, "cold_start_id": cold})
        )
    return root


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_separate_capture_switch_and_elapsed(lab, tmp_path):
    first = run(lab, tmp_path, "first", elapsed=90, cold="morning")
    run(lab, tmp_path, "second", cold="morning")
    run(lab, tmp_path, "third", capture=False, elapsed=3.2)
    result = summarize([tmp_path, first], details=True)
    assert result["success"] == result["attempts"] == result["restored"] == 3
    assert not result["reported_success_conflicts"]
    assert len(result["groups"]) == 2 and len(result["T05_wired"]) == 1
    t05 = result["T05_wired"][0]
    assert t05["successful_switch_only_elapsed_s"]["median"] == 3.2
    assert t05["same_target_repetition_verified"] is None
    captures = next(g for g in result["groups"] if g["profile"])
    assert captures["T02"]["post_restore_match"] == 2
    assert captures["T02"]["cold_start_ids"] == 1
    assert captures["T07"]["verified_payloads"] == 2
    assert captures["timing"]["host_drain_ms"]["n"] == 2
    t = captures["timing"]
    assert t["elapsed_s"] == {"n": 1, "missing": 1, "median": 90, "p95": 90, "max": 90}
    for name in ("switch_s", "restore_s", "export_s"):
        assert t[name] == {
            "n": 0,
            "missing": 2,
            "median": None,
            "p95": None,
            "max": None,
        }
    assert "usb_serial" not in json.dumps(result, allow_nan=False)


def test_percentiles_use_observations_only(lab, tmp_path):
    for i in range(20):
        run(lab, tmp_path, f"round-{i}", capture=False, elapsed=i + 1)
    report = summarize([tmp_path])
    assert report["T05_wired"][0]["successful_switch_only_elapsed_s"] == {
        "n": 20,
        "missing": 0,
        "median": 10.5,
        "p95": 19,
        "max": 20,
    }
    assert "details" not in report and report["attempts"] == 20
    assert "T07" not in report["groups"][0]


def test_partial_unfinished_and_orphan_remain_in_denominator(lab, tmp_path):
    first = run(lab, tmp_path, "first")
    pending = tmp_path / "pending"
    pending.mkdir()
    shutil.copyfile(first / "reservation.json", pending / "reservation.json")
    (pending / "unverified.partial").write_bytes(b"1")
    orphan = tmp_path / "orphan"
    orphan.mkdir()
    (orphan / "lost.partial").write_bytes(b"")
    lab.disconnect = True
    run(lab, tmp_path, "lost")
    report = summarize([tmp_path], details=True)
    assert report["attempts"] == 4 and report["incomplete"] == 2
    assert report["partial"] == 3 and report["unassigned"] == 1
    assert report["success"] == 1 and report["failures"] == {"lost": 1}
    assert report["groups"][0]["T07"]["verified_fraction"] == pytest.approx(1 / 3)
    assert not report["reported_success_conflicts"]


@pytest.mark.parametrize(
    "case",
    ["raw", "boot", "clock", "receipt", "elf", "checkpoint", "target", "path", "stale"],
)
def test_claimed_success_is_not_trusted(lab, tmp_path, case):
    folder = run(lab, tmp_path, "trial")
    path = folder / "result.json"
    r = json.loads(path.read_bytes())
    if case == "raw":
        (folder / "capture.iq8").write_bytes(lab.raw[::-1])
    elif case == "boot":
        r["after"]["boot"] = r["before"]["boot"]
    elif case == "clock":
        r["capture"]["boot"] = r["after"]["boot"]
    elif case == "receipt":
        r["capture"]["receipt"] = "IQ8CHAIN 179456 ESP_OK"
    elif case == "elf":
        r["switch"]["observed"]["running_elf"] = "0" * 64
    elif case == "target":
        r["switch"]["target"]["mac"] = "f" * 12
    elif case == "path":
        r["file"] = "../other.iq8"
    elif case == "stale":
        (folder / "stale.partial").write_bytes(lab.raw)
    else:
        (folder / "before-recovery.json").write_text("{}")
    path.write_text(json.dumps(r))
    result = summarize([folder])
    assert result["success"] == 0 and result["reported_success_conflicts"] == 1
    assert result["groups"][0]["T02"]["post_restore_match"] == 0


def test_distinct_frequency_and_streams_are_not_pooled(lab, tmp_path):
    run(lab, tmp_path, "baseline")
    lab.center = 2_462_000_000
    run(lab, tmp_path, "other")
    for label, foreign in [
        ("stream", {"stream_bench": True}),
        ("anchors", {"tx": "other"}),
    ]:
        folder = tmp_path / label
        folder.mkdir()
        (folder / "reservation.json").write_text(json.dumps({"plan": foreign}))
    result = summarize([tmp_path])
    assert result["attempts"] == 2 and len(result["groups"]) == 2
    assert len(result["T05_wired"]) == 1


def test_no_duplicate_credit_for_copies(lab, tmp_path):
    first = run(lab, tmp_path, "one")
    second = tmp_path / "two"
    shutil.copytree(first, second)
    report = summarize([first, second, tmp_path])
    assert (
        report["attempts"] == report["success"] == 1
        and len(report["duplicate_operations"]) == 1
    )
    (second / "capture.iq8").write_bytes(b"broken")
    report = summarize([tmp_path])
    assert report["attempts"] == 1 and not report["success"]
    assert report["errors"]["conflicting_copy"] == 1
    assert not report["groups"][0]["T07"]["verified_payloads"]


def test_unreadable_timing_does_not_invent_latencies_or_break_counts(lab, tmp_path):
    first = run(lab, tmp_path, "one", elapsed=2)
    path = first / "result.json"
    before = json.loads(path.read_bytes())
    path.write_text(
        json.dumps({**before, "elapsed_s": 7, "switch_s": True, "restore_s": -0.1})
    )
    second = run(lab, tmp_path, "two")
    (second / "timing.json").write_text("not json")
    report = summarize([tmp_path])
    assert report["success"] == 2
    assert report["groups"][0]["timing"]["elapsed_s"]["n"] == 0
    assert report["warnings"]["invalid_or_conflicting:elapsed_s"] == 1
    assert report["warnings"]["invalid:timing.json"] == 1


def test_not_recorded_as_full_failure_when_only_restore_failed(lab, tmp_path):
    folder = run(lab, tmp_path, "attempt")
    path = folder / "result.json"
    r = json.loads(path.read_bytes())
    r.update(success=False, restored=False, error="restore failed")
    path.write_text(json.dumps(r))
    report = summarize([tmp_path])
    assert report["groups"][0]["T07"]["verified_payloads"] == 1
    assert report["groups"][0]["T02"]["post_restore_match"] == 0
    assert report["entered_iq"] == 1 and report["restored"] == report["success"] == 0
    assert not report["reported_success_conflicts"]
