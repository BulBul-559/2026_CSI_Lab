"""Synthetic IQ8 and bound offline decoder replies. No serial or radio access."""

import json
import shutil

import numpy as np
import pytest
from test_iq_he import _json, _make
from test_iq_partial import _failed
from test_iq_timing_view import _latency_failure, _snapshot

from tools.acceptance import iq_air_activity as air
from tools.acceptance import iq_he, iq_partial


def _signal(n=160):
    samples = np.ones((n, air._BIN, 2), dtype=np.int8)
    samples[:, ::2] *= -1
    return samples


def test_remove_bin_dc_irrespective_of_order_and_mask_including_guards():
    data = _signal()
    data[:, :, 0] *= 2
    data[6:10] *= 4
    data[59:70] *= 16
    data[:, :, 1] += np.arange(len(data), dtype=np.int8)[:, None] % 20
    data[7, 0, 0] = 127
    data[11, 0, 1] = -128
    data[12, :] = 42
    hits = {"A": {"first": 61 * air._BIN, "end": 68 * air._BIN}}
    info, relative = air._bins(data.tobytes() + b"\x01\x02", hits)
    _, reversed_order = air._bins(data[:, :, ::-1].tobytes(), hits)
    np.testing.assert_allclose(relative, reversed_order)
    assert info == {
        "reference_power_counts2": 5,
        "reference_bins": 146,
        "masked_bins": 11,
        "clipped_bins": 2,
        "constant_bins": 1,
        "trailing_pairs": 1,
    }
    assert np.isnan(relative[59:70]).all()
    assert relative[58] == relative[70] == 0
    window = air._window(relative, 6 * air._BIN, 11 * air._BIN)
    assert window["above_fraction"] == 0.75
    assert window["bins"] == 5 and window["usable_bins"] == 4
    assert window["longest_above_us"] == 16  # clipped bin 7 interrupts the run
    assert air._window(relative, 6 * air._BIN + 1, 11 * air._BIN - 1)["bins"] == 3
    assert air._window(relative, 4, 1) is None
    assert air._window(relative, 4, 9)["above_fraction"] is None


@pytest.mark.parametrize("value", [0, -128, 127, 8])
def test_unusable_data_cannot_imply_a_quiet_receiver(value):
    raw = np.full_like(_signal(), value).tobytes()
    hit = {"A": {"first": 20101, "end": 22100}}
    rx = air._receiver(raw, "S31", hit, {"A": 1000}, {"A"})
    assert rx["status"] == "no_reference"
    assert rx["reference_bins"] == 0
    assert rx["background"]["above_fraction"] is None
    assert rx["background"]["longest_above_us"] is None
    assert rx["frames"]["A"]["nominal_to_guard"] is None
    assert rx["frames"]["A"]["before_nominal"]["usable_bins"] == 0
    json.dumps(rx, allow_nan=False)


def test_strict_local_windows_relative_to_decoded_frame():
    data = _signal(220)
    data[125:160] *= 4
    hit = {"A": {"first": 162 * air._BIN, "end": 185 * air._BIN}}
    rx = air._receiver(data.tobytes(), "C5", hit, {"A": 1000}, {"A"})
    assert rx["status"] == "measured"
    frame = rx["frames"]["A"]
    assert frame["offset_us"] == 296
    assert frame["before_nominal"]["above_fraction"] == 0
    assert frame["before_preamble"]["above_fraction"] == 1
    interval = frame["nominal_to_guard"]
    assert interval["above_fraction"] == 1 and interval["longest_above_us"] == 280
    assert interval["start_pair"] == 20_000 and interval["end_pair"] == 25_600


def test_failed_exchange_is_required_and_never_modifies_or_discloses(tmp_path, capsys):
    base, handoff, record = _latency_failure(tmp_path)
    prior = _snapshot(tmp_path)
    unbound = air.summarize([base])["rounds"][0]
    assert unbound["status"] == "no_bound_decode"
    assert not unbound["receivers"]
    assert air.main([str(tmp_path), "--partial", str(handoff)]) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["scope"] == "receiver-local-activity-only"
    assert "不能据此判断发射端" in result["limits"]
    (row,) = result["rounds"]
    assert row["status"] == "failed_round"
    assert row["failure_stage"] == "V" and row["failure_reason"] == "TIMEOUT"
    assert row["tx"]["V"]["callback_over_limit"] is True
    assert row["tx"]["V"]["after_return_us"] == 771
    assert set(row["tx"]) == {"A", "D1", "V"}
    a, b = row["receivers"]
    assert a["model"] == "C5" and a["frames"]["A"]["offset_us"] == -500
    assert b["model"] == "S31" and b["missing"] == ["A"]
    assert b["status"] == "incomplete_decode" and not b["frames"]
    assert _snapshot(tmp_path) == prior
    for secret in (
        tmp_path.name,
        record["run_id"],
        record["round"]["token_sha256"],
        *record["before"],
        "private",
        "mpdu",
        "same_event_verified",
        "@ILAT",
    ):
        assert secret not in output


def test_complete_decode_replayed_and_changes_detected(tmp_path):
    base, handoff, _ = _make(tmp_path)
    decoder = base / "decoder"
    handoff.rename(decoder)
    assert iq_he.verify(base, decoder)["same_event_verified"]
    (row,) = air.summarize([base])["rounds"]
    assert row["status"] == "complete_decode"
    a, b = row["receivers"]
    assert a["frames"]["A"]["offset_us"] == 0
    assert b["frames"]["B"]["offset_us"] == 0.65
    assert row["tx"]["B"]["after_return_us"] is None
    assert row["tx"]["B"]["callback_over_limit"] is False
    assert (
        air.summarize([base], dual_ltf=True)["rounds"][0]["status"] == "no_bound_decode"
    )
    (decoder / "evidence.json").write_text("{}", encoding="utf-8")
    (row,) = air.summarize([base])["rounds"]
    assert row["status"] == "no_bound_decode" and not row["receivers"]


def test_reject_receipt_substitution_missing_handoff_and_repeated_rounds(
    tmp_path, capsys
):
    base, handoff, reply = _failed(tmp_path)
    iq_partial.prepare(base, handoff)
    _json(handoff / "response.json", reply)
    with pytest.raises(ValueError, match="DUPLICATE_HANDOFF"):
        air.summarize([base], partial=[handoff, handoff])
    with pytest.raises(ValueError, match="MISSING_ROUND"):
        air.summarize([handoff], partial=[handoff])
    duplicate = tmp_path / "another"
    shutil.copytree(base, duplicate)
    with pytest.raises(ValueError, match="DUPLICATE_ROUND"):
        air.summarize([base, duplicate])
    reply["receivers"][0]["rows"][1]["frame"] = "00"
    _json(handoff / "response.json", reply)
    with pytest.raises(SystemExit):
        air.main([str(base), "--partial", str(handoff)])
    output = capsys.readouterr()
    assert not output.out and tmp_path.name not in output.err
    next(base.glob("*.iq8")).write_bytes(b"bad")
    with pytest.raises(ValueError):
        air.summarize([base], partial=[handoff])
