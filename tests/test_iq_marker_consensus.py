"""Fixed-threshold candidate diagnostics. No archived captures or RF needed."""

import json
from copy import deepcopy

import numpy as np
import pytest

from csi_lab.signal.iq_events import digest, relative_fit
from csi_lab.signal.iq_marker_consensus import assess_consensus

_POS = {"A": 2000, "D1": 21000, "V": 52000, "D2": 81000, "B": 102000}
_LENGTH = 2560
_ORDERS = {"left": "QI", "right": "IQ"}


def _case(*, drift=0, delays=None, periodic=False, repeat=False, bias=17):
    rng = np.random.default_rng(43)
    arrays = {mac: np.zeros((110000, 2), np.int8) for mac in _ORDERS}
    decoded = {mac: {} for mac in arrays}
    for label, start in _POS.items():
        values = rng.integers(-61, 62, (_LENGTH, 2), dtype=np.int8)
        if periodic and label == "B":
            values[:] = np.tile(values[:8], (_LENGTH // 8, 1))
        if label == "A":
            previous = values.copy()
        if repeat and label == "V":
            values[:] = previous
        for mac, order in _ORDERS.items():
            x = values
            first = start
            if mac == "right":
                x = np.column_stack((-x[:, 1], x[:, 0]))
                first += (
                    bias
                    + round((start - _POS["A"]) * drift / 1e6)
                    + (delays or {}).get(label, 0)
                )
            wire = x[:, ::-1] if order == "QI" else x
            arrays[mac][first : first + _LENGTH] = wire
            decoded[mac][label] = {
                "first": first,
                "end": first + _LENGTH,
                "confidence": 0.95,
                "mpdu_sha256": digest(label.encode()),
                "slice_sha256": digest(wire.tobytes()),
            }
    return {mac: x.tobytes() for mac, x in arrays.items()}, decoded


def _rebind(samples, decoded, mac, label):
    f = decoded[mac][label]
    f["slice_sha256"] = digest(samples[mac][2 * f["first"] : 2 * f["end"]])


def _assess(samples, decoded, targets=("D1", "D2"), orders=_ORDERS):
    previous = deepcopy(decoded)
    result = assess_consensus(samples, decoded, targets, orders=orders)
    assert decoded == previous
    assert result["diagnostic_only"] and not result["absolute_time_verified"]
    assert not result["sample_sync_verified"] and "relative_fit_supported" not in result
    assert "same_event_verified" not in result
    assert all(len(m["segments"]) == 5 for m in result["matches"].values())
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    if result["error"]:
        assert not result["candidate_supported"]
        assert result["reference_common_interval"] is result["common_samples"] is None
    return result


@pytest.mark.parametrize("bias", [17, -19])
def test_ordered_nonoverlapping_blocks_and_interval(bias):
    samples, decoded = _case(bias=bias)
    out = _assess(samples, decoded)
    assert out["candidate_supported"] and not out["errors"]
    assert out["fit"]["offset_samples"] == bias and out["fit"]["drift_ppm"] == 0
    assert out["common_samples"] == 110000 - abs(bias)
    assert out["reference_common_interval"] == [
        max(0, -bias),
        min(110000, 110000 - bias),
    ]
    for label, m in out["matches"].items():
        assert m["agreement"] == 5 and m["shift_samples"] == 0
        for i, row in enumerate(m["segments"]):
            assert row["accepted"] and row["confidence"] == pytest.approx(1.0)
            assert row["reference_index"] == _POS[label] + 640 + 256 * i
            assert row["peer_index"] == row["reference_index"] + bias
    assert not _assess(samples, decoded, orders=dict.fromkeys(samples, "IQ"))[
        "candidate_supported"
    ]


def test_local_noise_diagnoses_fifth_block_without_changing_original_verdict():
    samples, decoded = _case()
    y = np.frombuffer(samples["right"], np.int8).reshape(-1, 2).copy()
    start = decoded["right"]["B"]["first"] + 640
    rng = np.random.default_rng(7)
    for i in (2, 3):
        y[start + i * 256 : start + (i + 1) * 256] = rng.integers(
            -70, 71, (256, 2), dtype=np.int8
        )
        samples["right"] = y.tobytes()
        _rebind(samples, decoded, "right", "B")
        out = _assess(samples, decoded)
        mark = out["matches"]["B"]
        assert mark["agreement"] == 6 - i
        assert (
            not mark["segments"][2]["accepted"]
            and mark["segments"][2]["confidence"] < 0.8
        )
        assert out["candidate_supported"] == (i == 2)
        if i == 3:
            assert out["error"] == "INSUFFICIENT_SEGMENT_AGREEMENT"
        legacy = relative_fit(samples, decoded, ["D1", "D2"], orders=_ORDERS)
        assert legacy["error"] == "MARKER_AMBIGUOUS_OR_WEAK"


def test_periodic_false_peak_repeated_marker_and_disagreeing_votes():
    bad = _assess(*_case(periodic=True))
    assert bad["error"] == "INSUFFICIENT_SEGMENT_AGREEMENT"
    assert all(
        row["ambiguous"] and row["error"] == "AMBIGUOUS_PEAK"
        for row in bad["matches"]["B"]["segments"]
    )
    assert _assess(*_case(repeat=True))["error"] == "MARKERS_NOT_DISTINCT"
    samples, decoded = _case()
    y = np.frombuffer(samples["right"], np.int8).reshape(-1, 2).copy()
    for i in (1, 3):
        start = decoded["right"]["V"]["first"] + 640 + i * 256
        y[start + 5 : start + 261] = y[start : start + 256].copy()
        samples["right"] = y.tobytes()
        _rebind(samples, decoded, "right", "V")
        out = _assess(samples, decoded)
        hit = out["matches"]["V"]["segments"][i]
        assert hit["confidence"] == pytest.approx(1) and hit["shift_samples"] == 5
        assert not hit["accepted"]
        assert out["candidate_supported"] == (i == 1)
        if i == 1:
            assert hit["error"] == "DISAGREEING_PEAK"
        else:
            assert out["matches"]["V"]["agreement"] == 3


@pytest.mark.parametrize("distance", [-33, -32, 32, 33])
def test_bounded_search_does_not_follow_remote_peak(distance):
    samples, decoded = _case()
    for key in ("first", "end"):
        decoded["right"]["A"][key] -= distance
    _rebind(samples, decoded, "right", "A")
    result = _assess(samples, decoded)
    assert result["candidate_supported"] == (abs(distance) <= 32)
    if result["candidate_supported"]:
        assert result["matches"]["A"]["shift_samples"] == distance
        assert result["fit"]["offset_samples"] == 17


def test_affine_fit_leaves_v_and_both_targets_out():
    before = _assess(*_case(drift=80))
    assert before["candidate_supported"]
    assert before["fit"]["drift_ppm"] == pytest.approx(80)
    for delays in ({"V": 2}, {"D2": 8}):
        after = _assess(*_case(drift=80, delays=delays))
        assert not after["candidate_supported"]
        for k in ("scale", "offset_samples", "drift_ppm"):
            assert before["fit"][k] == after["fit"][k]
        if "V" in delays:
            assert after["error"] == "DRIFT_OR_V_RESIDUAL"
            assert after["fit"]["validation_residual_samples"] == pytest.approx(2)
        else:
            assert after["error"] == "TARGET_TIME_MISMATCH"
    fast = _assess(*_case(drift=120))
    assert fast["error"] == "DRIFT_OR_V_RESIDUAL"
    assert fast["fit"]["drift_ppm"] == pytest.approx(120)
    samples, decoded = _case(delays={"D1": 3, "V": 1})
    assert _assess(samples, decoded)["candidate_supported"]
    decoded["right"]["D1"]["end"] += 1
    _rebind(samples, decoded, "right", "D1")
    late = _assess(samples, decoded)
    assert late["error"] == "TARGET_TIME_MISMATCH"
    assert late["targets"]["D1"]["first_residual_samples"] == 3
    assert late["targets"]["D1"]["end_residual_samples"] == 4


def test_receiver_and_frame_identity_required_even_with_perfect_waveforms():
    samples, decoded = _case()
    for label in ("D1", "V"):
        for key in ("mpdu_sha256", "slice_sha256", "confidence"):
            changed = deepcopy(decoded)
            changed["right"][label][key] = (
                0.79 if key == "confidence" else digest(b"wrong")
            )
            out = _assess(samples, changed)
            assert out["error"] == (
                "TARGET_UNCONFIRMED" if label == "D1" else "MARKER_UNCONFIRMED"
            )
    changed = deepcopy(decoded)
    for mac in samples:
        changed[mac]["V"]["mpdu_sha256"] = changed[mac]["B"]["mpdu_sha256"]
    assert _assess(samples, changed)["error"] == "REPEATED_IDENTITY"
    del decoded["right"]["V"]
    assert _assess(samples, decoded)["error"] == "MARKER_UNCONFIRMED"
    with pytest.raises(ValueError, match="ORDER"):
        _assess(samples, decoded, orders={"left": "IQ"})
    with pytest.raises(ValueError, match="TARGET"):
        _assess(samples, decoded, targets=[])


def test_short_frames_overlap_and_missing_target():
    samples, decoded = _case()
    changed = deepcopy(decoded)
    for mac in samples:
        marker = changed[mac]["A"]
        marker["end"] = marker["first"] + 1343
        _rebind(samples, changed, mac, "A")
    assert _assess(samples, changed)["error"] == "MARKER_WINDOW_TOO_SHORT"
    changed = deepcopy(decoded)
    for mac in samples:
        changed[mac]["D1"].update(
            first=decoded[mac]["A"]["first"] + 1, end=decoded[mac]["A"]["end"] + 1
        )
        _rebind(samples, changed, mac, "D1")
    assert _assess(samples, changed)["error"] == "FRAME_ORDER_OR_OVERLAP"
    assert _assess(samples, decoded, targets=["D1"])["error"] == "UNEXPECTED_FRAME"
    for mac in samples:
        del decoded[mac]["D2"]
    assert _assess(samples, decoded)["error"] == "TARGET_UNCONFIRMED"
    assert _assess(samples, decoded, targets=["D1"])["candidate_supported"]
