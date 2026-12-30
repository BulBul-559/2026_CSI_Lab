"""Static scene checks use the selected packets, never their review labels."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_recording import Bench

from csi_lab.signal.processing import quality
from csi_lab.signal.spectrum import active_indices
from csi_lab.signal.stability import assess
from csi_lab.store import uid

hub = hub_fixture
K = active_indices(122)


def report(h, k=K, *, start=0, skip=0, rssi=None, end=None, first=1):
    frames = [
        SimpleNamespace(
            seq=(start + i + (skip if i >= 5 else 0)) & 0xFFFFFFFF,
            rssi=-45 if rssi is None else rssi[i],
        )
        for i in range(len(h))
    ]
    value = assess(h, k, frames, first=first, end=end)
    json.dumps(value, allow_nan=False)
    return value


@pytest.mark.parametrize("mid", [26, 28, 58, 122])
def test_notch_and_global_phase_are_static(mid):
    k = active_indices(mid)
    shape = 20 * np.exp(1j * 0.15 * k)
    h = np.exp(1j * np.arange(100)[:, None]) * shape
    h[:, 2:10] *= 0.03 * np.exp(1j * np.arange(100)[:, None] * 0.37)
    original = h.copy()
    s = report(h, k, start=0xFFFFFFF0)
    assert s["status"] == "stable" and s["missing"] == 0
    assert s["weak_tones"] == 8 and s["bad_cells"] == 0
    np.testing.assert_array_equal(h, original)


def test_single_tone_phase_spike_reported_despite_high_p05():
    h = np.full((100, len(K)), 25 + 0j)
    h[11, 35] *= 1j
    assert quality(h, K)["correlation"]["p05"] == pytest.approx(1)
    s = report(h, first=39, start=1001)
    assert s["status"] == "review"
    assert s["bad_cells"] == s["bad_packets"] == s["phase_cells"] == 1
    assert s["examples"][0] == 50
    peak = s["worst"]
    assert (peak["packet"], peak["seq"], peak["k"]) == (50, 1012, int(K[35]))
    assert abs(peak["phase_deg"]) > 85 and peak["delta_db"] == pytest.approx(0)


def test_window_slope_change_is_separate_from_phase_damage():
    h = np.full((100, len(K)), 25 + 0j)
    h[49] *= np.exp(0.04j * K)
    assert quality(h, K)["correlation"]["p05"] < 0.5
    s = report(h)
    assert s["status"] == "review" and s["ramp_peak_deg"] > 360
    assert s["phase_peak_deg"] < 1e-6 and s["bad_cells"] == 0
    assert 50 in s["examples"]


def test_isolated_broad_damage_and_near_dc():
    h = np.full((100, len(K)), 28 + 0j)
    h[61, 121:166] *= 0.12j
    assert quality(h, K)["correlation"]["p05"] == pytest.approx(1)
    s = report(h)
    assert s["status"] == "retake"
    assert s["bad_packets"] == 1 and s["longest_run"] == 1 and s["jumps"] == 2
    assert 45 <= s["bad_cells"] < 90 and s["phase_cells"] >= 45
    assert s["worst"]["k"] >= 2 and s["worst"]["packet"] == 62


@pytest.mark.parametrize("start", [0, 99, 176, 198])
def test_phase_patch_does_not_tilt_clean_tones(start):
    # A local burst must not rotate unaffected carriers over the threshold.
    h = np.full((100, len(K)), 25 + 0j)
    h[83] *= np.exp(1j * (1.25 + 0.015 * K))
    h[83, start : start + 44] *= 1.8j
    s = report(h)
    assert s["status"] == "retake" and s["examples"] == [84]
    assert s["max_cells"] == s["phase_cells"] == s["bad_cells"] == 44
    assert s["worst"]["k"] in K[start : start + 44]


def test_gain_burst_and_shape_drift_are_distinct():
    h = np.full((100, len(K)), 20 + 0j)
    h[5:10] *= 2
    s = report(h)
    assert s["status"] == "retake" and s["gain_peak_db"] > 6
    assert s["bad_cells"] == 0 and s["longest_run"] == 5 and s["jumps"] == 2
    assert s["shape_peak_db"] < 1e-6
    assert s["peak_packets"]["gain"] == 6
    drift = 10 ** (np.linspace(-2, 2, 100)[:, None] * np.sign(K) / 20)
    s = report(drift)
    assert s["drift_db"] > 2.9 and s["jumps"] == 0
    assert s["status"] == "retake"


def test_short_invalid_and_packet_integrity():
    h = np.ones((100, len(K)), complex)
    assert report(h[:4])["status"] == "insufficient"
    assert report(h, start=0xFFFFFFFC, skip=1)["status"] == "review"
    assert report(h, skip=5)["status"] == "retake"
    assert report(h, rssi=[-45] * 50 + [-55] * 50)["status"] == "retake"
    assert (
        report(h, end={"crc_errors": 1, "drops": 0, "end_reason": "complete"})["status"]
        == "review"
    )
    rssi = [-44] * 100
    rssi[41] = -58
    out = report(h, rssi=rssi, first=3)
    assert out["status"] == "retake" and out["peak_packets"]["rssi"] == 44
    h[2] = 0
    assert report(h)["status"] == "retake"
    h[2] = np.nan
    assert report(h)["examples"] == [3]


def test_sealed_health_and_recheck_keep_original_review(hub):
    b = Bench(hub)
    b.start()
    b.trigger()
    for role in "AB":
        b.push(role)
        b.end(role)
    b.drain()
    path = f"packages/{b.pid}"
    original = checked(hub.get(path + "/quality"))["items"]
    assert len(original) == 2
    assert all(q["metrics"]["stability"]["algorithm"] == "static-1" for q in original)
    checked(b.review("accepted"))
    previous = checked(hub.get(path + "/reviews"))
    latest = checked(hub.get(path))
    reports = []
    for ref in [20, 90]:
        checked(
            hub.post(
                path + "/quality",
                headers=headers(uid(), latest["version"]),
                json={"first": 20, "last": 90, "reference": ref},
            )
        )
        m = checked(hub.get(path + "/quality"))["items"][0]["metrics"]
        assert m["reference"] == ref and m["stability"]["count"] == 71
        assert m["stability"]["checks"][0]["label"] == "非完整窗口"
        assert all(20 <= j <= 90 for j in m["stability"]["examples"])
        reports.append(m["stability"])
    assert reports[0] == reports[1]
    assert checked(hub.get(path + "/reviews")) == previous
    assert len(checked(hub.get(path + "/quality?history=true"))["items"]) == 6
