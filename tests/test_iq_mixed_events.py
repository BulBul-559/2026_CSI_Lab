"""Offline two-receiver IQB1 checks with independently interleaved component orders."""

import json
from copy import deepcopy

import pytest
from test_iq_he import _json, _make

from csi_lab.signal.iq_events import digest
from csi_lab.signal.iq_h5 import read_package
from tools.acceptance import iq_anchor_report, iq_events, iq_he, iq_pair_h5


def test_reference_callback_clock_and_nominal_waveform_offsets(tmp_path):
    base, x, _ = _make(
        tmp_path, models=("C5", "S31"), orders=("QI", "IQ"), reference_callback_us=3092
    )
    record = iq_he._read(base / "result.json")
    proof = iq_he.verify(base, x)
    assert proof["same_event_verified"] and proof["relative_fit_supported"]
    evidence = iq_he._read(x / "evidence.json")
    h5 = tmp_path / "callback.h5"
    assert iq_pair_h5.archive(base, x, write=h5)["readback_verified"]
    manifest, parts = read_package(h5)
    for obj in (
        iq_he._read(x / "request.json"),
        proof,
        evidence,
        manifest["transmitter"],
    ):
        assert obj["tx_origin"] == "reference_callback"
        assert obj["tx_origin_us"] == 3092
    assert manifest["plan"]["tx_origin"] == "reference_callback"
    assert manifest["plan_hash"] == iq_he.fingerprint(record["plan"])
    assert manifest["transmitter"]["timebase"] == "tx_local_relative_to_R_submission"
    assert all(meta["trigger"]["proxy_delay_us"] == 49900 for _, meta in parts)
    (events,) = manifest["events"].values()
    for saved, original in zip(events, record["round"]["times"], strict=True):
        for key in ("scheduled_us", "submitted_us", "callback_us"):
            assert saved[key] == original[key]
    target = next(e for e in events if e["event_id"] == "D1")
    assert target["scheduled_us"] == 3092 + 50000 + 2000
    assert sorted(v["first"] for v in target["received"].values()) == [40000, 40013]
    # Even two mixed profiles with matching lead must never pool both Tx origins.
    x.rename(base / "decoder")
    (group,) = iq_anchor_report.summarize([base])["groups"]
    assert group["same_event_verified"] == 1
    assert group["timing"]["tx_R_callback_us"]["min"] == 3092
    assert group["timing"]["tx_D1_callback_us"]["min"] == 200
    assert group["profile"]["tx_origin"] == "reference_callback"
    old = deepcopy(record)
    del old["plan"]["tx_origin"]
    legacy = iq_anchor_report._profile(old)
    assert legacy == {k: v for k, v in group["profile"].items() if k != "tx_origin"}
    assert iq_he.fingerprint(legacy) != iq_he.fingerprint(group["profile"])
    for key in ("tx_origin", "tx_origin_us"):
        wrong = deepcopy(evidence)
        del wrong[key]
        assert not iq_events.audit(base, wrong)["same_event_verified"]
    for value in (3092.0, 3093, True):
        assert not iq_events.audit(base, {**evidence, "tx_origin_us": value})[
            "same_event_verified"
        ]
    # A consistent retiming in result.json must not be silently paired with
    # an earlier decoder handoff (the plan hash itself would be unchanged).
    original_times = record["round"]["times"]
    original_times[0]["callback_us"] += 1
    for item in original_times[1:]:
        for key in ("scheduled_us", "submitted_us", "callback_us"):
            item[key] += 1
    _json(base / "result.json", record)
    with pytest.raises(ValueError, match="REQUEST_CHANGED"):
        iq_pair_h5.archive(base, base / "decoder", verify=h5)


def test_callback_does_not_expand_timing_thresholds(tmp_path):
    base, x, _ = _make(
        tmp_path, shift=-10000, models=("S31", "C5"), reference_callback_us=3092
    )
    proof = iq_he.verify(base, x)
    assert proof["trigger_verified"] and not proof["same_event_verified"]
    assert proof["errors"] == ["INVALID_OR_PARTIAL_INTERVAL"]
    original = iq_he._read(base / "result.json")
    for change in ("rename", "nonmixed"):
        broken = deepcopy(original)
        plan = broken["plan"]
        if change == "rename":
            plan["tx_origin"] = "submit"
        else:
            del plan["rx_models"], plan["tx_model"]
        broken["round"]["plan_hash"] = iq_he.fingerprint(plan)
        with pytest.raises(ValueError):
            iq_events._schedule_check(broken)
    for mode in ("r_submit", "r_late", "shifted", "submit_late", "late", "legacy"):
        record = deepcopy(original)
        times = record["round"]["times"]
        if mode == "r_submit":
            times[0]["submitted_us"] = 1
        elif mode == "r_late":
            times[0]["callback_us"] = 4001
        elif mode == "shifted":
            for item in times[1:]:
                for key in ("scheduled_us", "submitted_us", "callback_us"):
                    item[key] -= 3092
        elif mode == "submit_late":
            times[1]["submitted_us"] += 201
            times[1]["callback_us"] += 1
        elif mode == "late":
            times[1]["callback_us"] += 301
        else:
            del record["plan"]["tx_origin"]
            record["round"]["plan_hash"] = iq_he.fingerprint(record["plan"])
        with pytest.raises(ValueError, match="INVALID_TX_TIMING"):
            iq_events._schedule_check(record)


@pytest.mark.parametrize("models", [("C5", "S31"), ("S31", "C5")])
@pytest.mark.parametrize("orders", [("QI", "IQ"), ("IQ", "QI"), ("QI", "QI")])
def test_receiver_model_order_and_verified_raw_bytes(tmp_path, models, orders):
    base, x, _ = _make(tmp_path, models=models, orders=orders)
    request = iq_he._read(x / "request.json")
    rx = [r["mac"] for r in request["receivers"]]
    assert tuple(r["model"] for r in request["receivers"]) == models
    proof = iq_he.verify(base, x)
    assert proof["same_event_verified"] and proof["relative_fit_supported"]
    assert not proof["sample_sync_verified"] and not proof["absolute_time_verified"]
    assert proof["alignment"]["fit"]["offset_samples"] == 13
    assert proof["alignment"]["fit"]["validation_residual_samples"] == 0
    h5 = tmp_path / "mixed.h5"
    assert iq_pair_h5.archive(base, x, write=h5)["readback_verified"]
    manifest, parts = read_package(h5)
    assert manifest["transmitter"]["model"] == "C5"
    assert manifest["plan"]["rx_models"] == list(models)
    assert manifest["plan_hash"] == iq_he.fingerprint(manifest["plan"])
    for raw, meta in parts:
        mac = meta["item_id"]
        i = rx.index(mac)
        assert meta["model"] == models[i]
        assert meta["order"] == orders[i] == proof["receivers"][mac]["order"]
        assert meta["order_verified"] is False
        assert meta["trigger"]["proxy_delay_us"] == 49500
        assert meta["sample_count"] == 179456
        assert raw == (base / (mac + ".iq8")).read_bytes()
        assert digest(raw) == meta["sha256"] == request["receivers"][i]["sha256"]
        for row in proof["receivers"][mac]["decoded"].values():
            assert row["slice_sha256"] == digest(raw[row["first"] * 2 : row["end"] * 2])


def test_no_opportunistic_order_selection_or_partial_declaration(tmp_path):
    base, x, _ = _make(tmp_path, models=("C5", "S31"))
    assert iq_he.verify(base, x)["relative_fit_supported"]
    evidence = iq_he._read(x / "evidence.json")
    swapped = deepcopy(evidence)
    for row in list(swapped["receivers"].values())[1]["frames"]:
        row["order"] = "IQ"
    wrong = iq_events.audit(base, swapped)
    assert not wrong["relative_fit_supported"]
    assert wrong["alignment"]["error"] == "MARKER_AMBIGUOUS_OR_WEAK"
    for change in ("one", "all", "mixed", "invalid"):
        broken = deepcopy(evidence)
        frames = list(broken["receivers"].values())[1]["frames"]
        if change in ("one", "all"):
            for frame in frames[:1] if change == "one" else frames:
                del frame["order"]
        else:
            frames[0]["order"] = "IQ" if change == "mixed" else "XX"
        checked = iq_events.audit(base, broken)
        assert (
            not checked["same_event_verified"] and not checked["relative_fit_supported"]
        )
        assert checked["errors"] == ["INCONSISTENT_COMPONENT_ORDER"]


def test_conflicting_decoded_orders_are_rejected_before_evidence(tmp_path):
    base, x, _ = _make(tmp_path, conflict=True)
    with pytest.raises(ValueError, match="INCONSISTENT_COMPONENT_ORDER"):
        iq_he.verify(base, x)
    assert not (x / "evidence.json").exists() and not (x / "audit.json").exists()


def test_legacy_c5_shared_order_evidence_and_h5_are_stable(tmp_path):
    base, x, _ = _make(tmp_path, orders=("QI", "QI"))
    assert all("model" not in r for r in iq_he._read(x / "request.json")["receivers"])
    proof = iq_he.verify(base, x)
    assert proof["same_event_verified"] and proof["relative_fit_supported"]
    evidence = iq_he._read(x / "evidence.json")
    assert all(
        "order" not in frame
        for rx in evidence["receivers"].values()
        for frame in rx["frames"]
    )
    assert iq_events.audit(base, evidence) == proof
    h5 = tmp_path / "legacy.h5"
    iq_pair_h5.archive(base, x, write=h5)
    manifest, parts = read_package(h5)
    assert "rx_models" not in manifest["plan"]
    assert all(meta["model"] == "C5" and meta["order"] == "QI" for _, meta in parts)


def test_wrong_receipt_or_wrong_model_cannot_pass(tmp_path):
    base, x, _ = _make(tmp_path, models=("S31", "C5"))
    path = base / "result.json"
    original = json.loads(path.read_bytes())
    for mode in ("misbound", "dma", "crc", "clock"):
        report = deepcopy(original)
        row = report["round"]["receivers"][report["plan"]["rx"][0]]
        if mode == "misbound":
            c5 = report["round"]["receivers"][report["plan"]["rx"][1]]
            row["receipt"] = c5["receipt"].rsplit(" ", 1)[0] + " " + row["crc32"]
        else:
            parts = row["receipt"].split()
            parts[{"crc": 2, "dma": 4, "clock": 5}[mode]] = (
                "00000000" if mode == "crc" else "9"
            )
            row["receipt"] = " ".join(parts)
        _json(path, report)
        assert not iq_events.audit(base)["trigger_verified"]
        with pytest.raises(ValueError):
            iq_he.verify(base, x)
        assert not (x / "evidence.json").exists()
