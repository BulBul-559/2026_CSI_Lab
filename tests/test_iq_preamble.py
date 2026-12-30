"""Only locally synthesized IQ8 and the existing C5 telemetry doubles."""

import json

import numpy as np
import pytest
from test_iq_events import TAG, fixture

from csi_lab.signal.iq_preamble import _LONG, _SHORT, RATE, preamble_windows
from tools.acceptance.iq_preamble import inspect_capture, main

EVENTS = {"A": {"offset_us": 1000}}
CENTER = 20000
FRAME = np.r_[np.tile(_SHORT, 10), _LONG[-32:], _LONG, _LONG]


def waveform(hits=(), *, cfo=210000, order="IQ", count=40000, seed=12):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=count) + 1j * rng.normal(size=count)
    for first, gain, ref in hits:
        x[first : first + len(ref)] += ref * gain * 25
    x *= np.exp(2j * np.pi * cfo / RATE * np.arange(count) + 0.8j)
    values = np.column_stack([x.real + 6, x.imag - 4])
    if order == "QI":
        values = values[:, ::-1]
    return values.round().clip(-128, 127).astype("i1").tobytes()


def test_known_20mhz_preamble_samples():
    # Unwindowed IDFT convention; verify phase, signs, FFT bins and GI.
    np.testing.assert_allclose(
        FRAME[[0, 1, 2, 3, 160, 161, 192, 193, 194, 195]] * np.sqrt(52) / 64,
        [
            0.046 + 0.046j,
            -0.13244 + 0.00234j,
            -0.01347 - 0.07853j,
            0.14276 - 0.01265j,
            -0.15625,
            0.01228 - 0.09760j,
            0.15625,
            -0.00512 - 0.12033j,
            0.03975 - 0.11116j,
            0.09683 + 0.08280j,
        ],
        atol=1e-5,
    )


@pytest.mark.parametrize(("order", "cfo"), [("QI", -350000), ("IQ", 210000), ("IQ", 0)])
def test_recover_cfo_start_and_order_without_identity(order, cfo):
    k = CENTER - 53
    src = waveform([(k, 1, FRAME), (1000, 1, FRAME)], order=order, cfo=cfo)
    r = preamble_windows(src, EVENTS)
    json.dumps(r, allow_nan=False)
    assert r["timing"]["A"] == {"status": "candidate", "first": k, "order_hint": order}
    view = r["orders"][order]
    assert view["outside_count"] == 1 and view["outside"][0]["first"] == 1000
    row = view["slots"]["A"]
    assert row["offset_us"] == -2.65
    p = row["groups"][0]
    assert p["score"] > 0.95 and min(p["ltf_matches"]) > 0.95
    assert abs(p["cfo_hz"] - cfo) < 3000
    assert not any(v for k, v in r.items() if k.endswith("_verified"))


@pytest.mark.parametrize(
    ("gain", "delay", "status"),
    [
        (0.5, 6, "multipath_candidate"),
        (1, 12, "ambiguous_paths"),
        (0.9, 60, "ambiguous_peaks"),
        (0.9, 2500, "repeated_candidate"),
    ],
)
def test_close_paths_are_separate_from_repeated_frames(gain, delay, status):
    raw = waveform([(CENTER, 1, FRAME), (CENTER + delay, gain, FRAME)])
    row = preamble_windows(raw, EVENTS, order="IQ")["orders"]["IQ"]["slots"]["A"]
    assert row["status"] == status
    if status == "multipath_candidate":
        assert (
            row["first"] == CENTER
            and row["groups"][0]["nearby_peaks"][0]["delta_samples"] == delay
        )
    else:
        assert row["first"] is None and row["offset_us"] is None


def test_order_conflict_has_no_selected_start():
    raw = waveform([(CENTER, 1, FRAME), (CENTER + 3000, 1, FRAME.conj())])
    row = preamble_windows(raw, EVENTS)["timing"]["A"]
    assert row == {"first": None, "status": "ambiguous_order", "order_hint": None}


@pytest.mark.parametrize("extra", [None, "missing", "repeated"])
def test_full_window_spacing_cannot_upgrade_outside_peaks(extra):
    events = {
        k: {"offset_us": t}
        for k, t in zip(("A", "D1", "V", "B"), (1000, 2000, 3500, 7000), strict=True)
    }
    indices = [10290, 29775, 59324, 129643]
    if extra == "missing":
        del indices[2]
    if extra == "repeated":
        indices.append(131000)
    raw = waveform([(i, 1, FRAME) for i in indices], count=163840, order="QI")
    result = preamble_windows(raw, events)
    assert all(a["status"] == "missing" for a in result["timing"].values())
    assert not result["same_event_verified"]
    assert not result["sample_sync_verified"]
    row = result["orders"]["QI"]["spacing"]
    if extra is None:
        assert row["status"] == "spacing_candidate"
        assert [a["first"] for a in row["candidates"].values()] == indices
        assert row["spread_us"] == pytest.approx(48.3)
    else:
        assert row["status"] == (
            "no_complete_sequence" if extra == "missing" else "ambiguous_sequence"
        )
        assert "candidates" not in row


@pytest.mark.parametrize(
    "kind", ["tone", "silence", "noise", "short_only", "wrong_long", "partial"]
)
def test_reject_missing_or_impostor_even_with_energy(kind):
    rng = np.random.default_rng(1)
    choices = {
        "tone": np.exp(2j * np.pi * np.arange(1600) / 16),
        "silence": np.zeros(2000),
        "noise": rng.normal(size=2200) + 1j * rng.normal(size=2200),
        "short_only": np.tile(_SHORT, 20),
        "wrong_long": np.r_[FRAME[:160], np.tile(rng.normal(size=64), 3)],
        "partial": FRAME[:245],
    }
    raw = waveform([(CENTER, 1, choices[kind])]) if kind != "silence" else bytes(80000)
    result = preamble_windows(raw, EVENTS)
    assert result["timing"]["A"]["status"] == "missing"
    if kind != "silence":
        assert result["energy"]["A"]["energy_candidate"]


def test_raw_cli_is_unbound_and_rejects_out_of_range(tmp_path, capsys):
    path = tmp_path / "x.iq8"
    path.write_bytes(waveform([(CENTER, 1, FRAME)], count=163840))
    assert main([str(path), "--slots-us", "2000"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["trigger_verified"]
    assert report["receivers"]["unbound"]["timing"]["A"]["first"] == CENTER
    with pytest.raises(ValueError):
        inspect_capture(path)
    with pytest.raises(ValueError):
        preamble_windows(path.read_bytes(), {"A": {"offset_us": 100}})
    with pytest.raises(ValueError):
        preamble_windows(path.read_bytes(), {**EVENTS, "B": {"offset_us": 1001}})


def test_anchor_identity_and_crc_still_required(tmp_path):
    dest, _ = fixture(tmp_path, short=True)
    r = inspect_capture(dest)
    assert r["trigger_verified"] and not r["same_event_verified"]
    assert not r["relative_fit_supported"] and not r["absolute_time_verified"]
    assert TAG.hex() not in json.dumps(r)
    for board in r["receivers"].values():
        assert all(slot["status"] == "missing" for slot in board["timing"].values())
    path = next(dest.glob("*.iq8"))
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    with pytest.raises(ValueError):
        inspect_capture(dest)
