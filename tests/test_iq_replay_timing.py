"""Recheck an isolated, synthetic HE20 export without hardware or MATLAB."""

import hashlib
from copy import deepcopy

import pytest
from test_iq_he import _make
from test_iq_s31_callback_cli import _synthetic, station

from csi_lab import iq_station_binding
from csi_lab.hardware.iq_anchor import fingerprint
from csi_lab.signal import iq_h5, iq_replay
from csi_lab.store import digest, encode
from tools.acceptance import iq_he, iq_pair_h5


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    base, exchange, _ = _synthetic(tmp_path_factory.mktemp("s31-replay"), ("QI", "IQ"))
    assert iq_he.verify(base, exchange)["same_event_verified"]
    path = base.with_suffix(".h5")
    iq_pair_h5.archive(base, exchange, write=path)
    manifest, parts = iq_h5.read_package(path)
    assert manifest["transmitter"]["tx_origin_us"] == 417
    assert all(meta["model"] == "C5" for _, meta in parts)
    return manifest, parts


def _write(path, m, parts):
    m["plan_hash"] = fingerprint(m["plan"])
    iq_h5.write_package(path, m, parts)
    return path


def test_callback_keeps_native_sample_offsets_and_limits(package, tmp_path):
    m, parts = deepcopy(package)
    events = next(iter(m["events"].values()))
    for e in events[1:]:
        e["submitted_us"] = e["scheduled_us"] + 200
        e["callback_us"] = e["callback_deadline_us"]
    path = _write(tmp_path / "valid.h5", m, parts)
    report = iq_replay.describe(path)
    assert report["same_event_verified"] and not report["sample_sync_verified"]
    assert [s["events"][1]["first"] for s in report["segments"]] == [40000, 40013]
    assert events[2]["scheduled_us"] == 52417
    assert iq_replay.preview(path, 0, expected_sha256=report["sha256"])["verified"]


@pytest.mark.parametrize(
    "case",
    [
        "model",
        "legacy-plan",
        "omitted-model",
        "missing-reference",
        "missing-plan-origin",
        "zero-origin",
        "numeric-origin",
        "origin-role",
        "clock",
        "reference-callback",
        "late-reference",
        "reference-start",
        "nominal-slot",
        "shifted",
        "late-submit",
        "late-callback",
        "deadline",
        "proxy",
        "lead",
        "wrong-rate",
        "wrong-channel",
        "out-of-window",
        "api-callback",
    ],
)
def test_rehashed_timing_claims_rejected(package, tmp_path, case):
    m, parts = deepcopy(package)
    tx, plan = m["transmitter"], m["plan"]
    events = next(iter(m["events"].values()))
    ref, target = events[0], events[2]
    match case:
        case "model":
            tx["model"] = "C5"
        case "legacy-plan":
            for key in ("tx_model", "rx_models", "tx_origin"):
                del plan[key]
        case "omitted-model":
            del tx["model"]
        case "missing-reference":
            del tx["tx_origin_us"]
        case "missing-plan-origin":
            del plan["tx_origin"]
        case "zero-origin":
            tx["tx_origin_us"] = 0
        case "numeric-origin":
            tx["tx_origin_us"] = float(ref["callback_us"])
        case "origin-role":
            tx["tx_origin"] = "reference_submission"
        case "clock":
            tx["timebase"] = "tx_local_relative_to_R"
        case "reference-callback":
            ref["callback_us"] += 1
        case "late-reference":
            ref.update(callback_us=4001, callback_deadline_us=4001)
        case "reference-start":
            ref["submitted_us"] = 1
        case "nominal-slot":
            plan["schedule_us"][1] += 1
        case "shifted":
            for key in (
                "scheduled_us",
                "submitted_us",
                "callback_us",
                "callback_deadline_us",
            ):
                target[key] -= tx["tx_origin_us"]
        case "late-submit":
            target["submitted_us"] = target["scheduled_us"] + 201
            target["callback_us"] = target["submitted_us"] + 10
        case "late-callback":
            target["callback_us"] = target["callback_deadline_us"] + 1
            target["callback_deadline_us"] += 2
        case "deadline":
            target["callback_deadline_us"] += 1
        case "proxy":
            parts[-1][1]["trigger"]["proxy_delay_us"] += 1
        case "lead":
            plan["rx_lead_us"] = 500
        case "wrong-rate":
            plan["rate_hz"] = 19000000
            for _, s in parts:
                s["rate_hz"] = plan["rate_hz"]
        case "wrong-channel":
            plan["center_hz"] = 2412000000
            for _, s in parts:
                s["center_hz"] = plan["center_hz"]
        case "out-of-window":
            raw, s = parts[-1]
            hit = target["received"][s["item_id"]]
            first = 40000 + 8001
            hit.update(
                first=first,
                end=first + 2048,
                slice_sha256=hashlib.sha256(
                    raw[2 * first : 2 * (first + 2048)]
                ).hexdigest(),
            )
        case "api-callback":
            plan["tx_latency"] = True
            tx["latency"] = {
                "status": "bound",
                "events": {
                    e["event_id"]: {
                        "callback_us": e["callback_us"],
                        "api_enter_us": e["submitted_us"] + 1,
                        "submit_to_api_us": 1,
                    }
                    for e in events
                },
            }
            tx["latency"]["events"]["R"]["callback_us"] += 1
    path = _write(tmp_path / "altered.h5", m, parts)
    with pytest.raises(iq_replay.DualTimingMismatch):
        iq_replay.describe(path)
    with pytest.raises(iq_replay.DualTimingMismatch):
        iq_replay.preview(path, 0, expected_sha256=iq_replay.file_digest(path))


def test_station_mismatch_does_not_hide_a_damaged_cutout(package, tmp_path):
    m, parts = deepcopy(package)
    plan = m["plan"]
    doc = plan["published"] = station(plan)
    plan["trace_tail"] = list(iq_station_binding.STATION_TAIL)
    matched = _write(tmp_path / "matched.h5", m, parts)
    assert (
        iq_station_binding.inspect_file(matched, iq_replay.file_digest(matched))[0]
        == "matched"
    )
    doc["station"]["slots_us"] = [2100]
    doc["sha256"] = digest(encode(doc["station"]))
    altered = _write(tmp_path / "altered.h5", m, parts)
    assert iq_station_binding.inspect_file(altered, iq_replay.file_digest(altered)) == (
        "mismatch",
        None,
    )
    with pytest.raises(iq_replay.DualTimingMismatch):
        iq_replay.describe(altered)
    target = next(iter(m["events"].values()))[2]
    target["received"][plan["rx"][1]]["slice_sha256"] = "e" * 64
    damaged = _write(tmp_path / "damaged.h5", m, parts)
    with pytest.raises(ValueError) as exc:
        iq_station_binding.inspect_file(damaged, iq_replay.file_digest(damaged))
    assert not isinstance(exc.value, iq_replay.DualTimingMismatch)


def test_existing_mixed_origin_preserved(tmp_path):
    root, exchange, _ = _make(
        tmp_path, models=("C5", "S31"), reference_callback_us=3092
    )
    assert iq_he.verify(root, exchange)["same_event_verified"]
    path = tmp_path / "existing.h5"
    iq_pair_h5.archive(root, exchange, write=path)
    assert iq_replay.describe(path)["same_event_verified"]
