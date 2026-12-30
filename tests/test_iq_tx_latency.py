"""ILAT is a terminal diagnostic, not a second authority for TX success."""

import json
from unittest.mock import Mock

import pytest
from test_iq_anchor_cli import Wire, scheduled
from test_iq_anchor_report import read, write
from test_iq_events import fixture

from tools.acceptance import iq_anchor as cli
from tools.acceptance import iq_anchor_report as report
from tools.acceptance import iq_tx_latency as timing
from tools.acceptance.iq_pair_h5 import _plan

SLOTS = [1000, 2000, 3500, 0, 7000]


def _timed(tmp_path):
    base, _ = fixture(tmp_path, one_slot=True)
    doc = read(base / "result.json")
    plan = doc["plan"]
    plan["tx_latency"] = True
    r = doc["round"]
    r["plan_hash"] = cli.fingerprint(plan)
    n = r["round_no"]
    r["tx_latency"] = [
        f"@ILAT {n} {i} {item['submitted_us'] + 2} {item['submitted_us'] + 19} {item['callback_us']}"
        for i, item in enumerate(r["times"])
    ]
    write(base / "reservation.json", {**read(base / "reservation.json"), "plan": plan})
    return base, doc, r


def test_trace_bound_to_manifest_and_termination(tmp_path):
    wire = Wire()
    old = scheduled(wire, tmp_path)
    tx = old["tx"]
    assert "tx_latency" not in old
    path = tmp_path / "c5-pair.json"
    pair = read(path)
    pair["csi"]["commands"].append("@ILAT ")
    write(path, pair)
    plan = cli.layout(wire, tx, old["rx"], tmp_path, [2000])
    assert plan["tx_latency"] is True
    clean = json.loads(json.dumps(plan))
    assert _plan(clean) == clean
    with pytest.raises(ValueError):
        _plan({**clean, "tx_latency": 1})
    sender = Mock()
    data = {
        "round_no": 3,
        "sent": True,
        "tx_status": "@ISTAT 3 failed 1 1 5 TIMEOUT held",
    }
    timing.collect(sender, data, SLOTS)
    assert not sender.mock_calls
    data["tx_status"] = "@ISTAT 3 failed 1 1 5 TIMEOUT home"
    lines = ["@ILAT 3 0 3 120 5001", *(f"@ILAT 3 {i} -1 -1 -1" for i in range(1, 5))]
    sender.line.side_effect = lines
    timing.collect(sender, data, SLOTS)
    assert data["tx_latency"] == lines
    assert sender.expect.call_count == 2
    assert [call.args[0] for call in sender.send.call_args_list] == [
        f"ILAT {i}" for i in range(5)
    ]


@pytest.mark.parametrize(
    "reply",
    [OSError("private"), "@ILAT 4 0 0 120 130", "@ILAT 3 0 120 0 140", "private"],
)
def test_wrong_reply_stops_reads_without_throwing_away_capture(reply):
    sender = Mock()
    data = {
        "round_no": 3,
        "sent": True,
        "tx_status": "@ISTAT 3 done 5 5 5 - home",
        "trigger_verified": True,
    }
    sender.line.side_effect = [reply]
    timing.collect(sender, data, SLOTS)
    assert data["tx_latency_error"] == "ILAT_READ_FAILED" and "tx_latency" not in data
    assert sender.send.call_count == 1 and data["trigger_verified"]
    assert "private" not in str(data)


def test_latency_groups_and_early_callback(tmp_path):
    base, doc, r = _timed(tmp_path)
    r["tx_latency"][0] = f"@ILAT {r['round_no']} 0 3 225 200"
    write(base / "result.json", doc)
    summary = report.summarize([base], details=True)
    assert summary["trigger_verified"] == 1
    group = summary["groups"][0]["tx_latency"]
    assert group["coverage"] == {"bound": 1}
    ref = group["stages"]["R"]
    assert ref["callback_before_return"] == 1
    assert ref["after_return_us"]["missing"] == 1
    assert ref["api_to_callback_us"]["median"] == 197
    assert ref["api_duration_us"]["median"] == 222
    assert group["stages"]["A"]["after_return_us"]["p95"] == 181
    assert "@ILAT" not in json.dumps(summary)
    # A forged clock domain must never produce even partial statistics.
    r["tx_latency"][3] = f"@ILAT {r['round_no']} 3 53502 53520 53701"
    write(base / "result.json", doc)
    checked = report.inspect(base)
    assert checked["tx_latency"] == {"status": "rejected", "events": {}}
    assert checked["trigger_verified"]


def test_latency_only_accepts_bound_prefix_and_stops_at_failure(tmp_path):
    base, doc, r = _timed(tmp_path)
    n = r["round_no"]
    r.update(
        times=[],
        tx_status=f"@ISTAT {n} failed 1 1 5 TIMEOUT home",
        trigger_verified=False,
        failed_times=[f"@ITIME {n} 0 R 0 0 0 0 5788 1"],
        tx_latency=[
            f"@ILAT {n} 0 3 81 5788",
            *(f"@ILAT {n} {i} -1 -1 -1" for i in range(1, 5)),
        ],
    )
    write(base / "result.json", doc)
    checked = report.inspect(base)
    assert checked["tx_latency"]["events"]["R"]["after_return_us"] == 5707
    assert list(checked["tx_latency"]["events"]) == ["R"]
    assert not checked["trigger_verified"]
    r["tx_latency"][1] = f"@ILAT {n} 1 51001 51050 -1"
    write(base / "result.json", doc)
    assert report.inspect(base)["tx_latency"]["status"] == "rejected"
    r.update(
        tx_status=f"@ISTAT {n} failed 1 1 5 SEND home",
        failed_times=[f"@ITIME {n} 0 R 0 0 0 0 257 1"],
    )
    r["tx_latency"][0] = f"@ILAT {n} 0 3 81 257"
    write(base / "result.json", doc)
    checked = report.inspect(base)
    assert checked["tx_latency"]["events"]["A"]["api_duration_us"] == 49
    assert checked["tx_latency"]["events"]["A"]["callback_us"] is None
    assert not checked["tx_timing_verified"]


@pytest.mark.parametrize("status", ["bound", "missing", "rejected", "legacy"])
def test_latency_archive_roundtrip_and_privacy(tmp_path, status):
    from test_iq_events import TAG
    from test_iq_he import _make

    from csi_lab.signal.iq_h5 import read_package
    from tools.acceptance import iq_he, iq_pair_h5

    base, exchange, reply = _make(
        tmp_path, models=("C5", "S31"), reference_callback_us=1875
    )
    doc = read(base / "result.json")
    trial = doc["round"]
    n = trial["round_no"]
    private = "private-latency-transport"
    reply["decoder"] = str(tmp_path / "private-test-decoder")
    if status != "legacy":
        doc["plan"]["tx_latency"] = True
        trial["plan_hash"] = reply["plan_hash"] = cli.fingerprint(doc["plan"])
        reservation = read(base / "reservation.json")
        write(base / "reservation.json", {**reservation, "plan": doc["plan"]})
    if status == "missing":
        trial["tx_latency_error"] = private
    else:
        trial["tx_latency"] = [
            f"@ILAT {n} {i} {e['submitted_us'] + 3} {e['submitted_us'] + 20} {e['callback_us']}"
            for i, e in enumerate(trial["times"])
        ]
        # The Wi-Fi callback can precede return from the asynchronous API.
        trial["tx_latency"][0] = f"@ILAT {n} 0 3 1900 1875"
        if status == "rejected":
            trial["tx_latency"][-1] = f"@ILAT {n} 4 {private}"
    write(base / "result.json", doc)
    # Keep the fixture's original handoff intact. Bind the new request to
    # the updated plan and recompute all independent evidence before export.
    if status != "legacy":
        exchange = tmp_path / "latency-exchange"
        iq_he.prepare(base, exchange)
    write(exchange / "response.json", reply)
    audit = iq_he.verify(base, exchange)
    assert audit["same_event_verified"] and audit["relative_fit_supported"]
    path = tmp_path / "paired.h5"
    summary = iq_pair_h5.archive(base, exchange, write=path)
    assert iq_pair_h5.archive(base, exchange, verify=path) == summary
    assert summary["readback_verified"] and summary["same_event_verified"]
    manifest, parts = read_package(path)
    assert manifest["plan"] == doc["plan"]
    assert manifest["plan_hash"] == trial["plan_hash"]
    assert manifest["verification"]["audit_sha256"] == cli.fingerprint(audit)
    assert manifest["trigger_verified"] and manifest["same_event_verified"]
    assert (
        not manifest["sample_sync_verified"] and not manifest["absolute_time_verified"]
    )
    assert manifest["alignment"] == audit["alignment"]
    assert len(parts) == 2
    for raw, meta in parts:
        assert raw == (base / f"{meta['item_id']}.iq8").read_bytes()
    tx = manifest["transmitter"]
    assert tx["tx_origin_us"] == 1875 and tx["rf_time_uncertainty_us"] is None
    if status == "legacy":
        assert "latency" not in tx
    elif status == "bound":
        assert tx["latency"]["status"] == "bound"
        events = tx["latency"]["events"]
        assert set(events) == {"R", "A", "D1", "V", "B"}
        assert events["R"]["callback_before_return"] is True
        assert events["R"]["after_return_us"] is None
        assert events["R"]["api_duration_us"] == 1897
        assert events["A"]["after_return_us"] == 180
        assert events["D1"]["api_enter_us"] == 52000 + 1875 + 3
    else:
        assert tx["latency"] == {"status": status, "events": {}}
    encoded = json.dumps([manifest, summary]).encode()
    binary = path.read_bytes()
    for marker in (
        "@ILAT",
        "@ITIME",
        "tx_latency_error",
        private,
        "private-test-decoder",
        tmp_path.name,
        TAG.hex(),
        trial["token_sha256"],
        "mpdu_hex",
        reply["receivers"][0]["rows"][1]["frame"],
    ):
        assert marker.encode() not in encoded and marker.encode() not in binary
