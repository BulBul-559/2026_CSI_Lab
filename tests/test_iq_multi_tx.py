"""T12: two distinct clocks, no real transmitter or capture adapter."""

import json
from copy import deepcopy

import pytest

from csi_lab.hardware.iq_multi_tx import assess
from tools.acceptance.iq_multi_tx import example, main


@pytest.fixture(scope="module")
def sample():
    return example()


@pytest.fixture
def study(sample):
    return deepcopy(sample)


def exact(t):
    for board in (*t["tx"].values(), t["rx"]):
        board.update(anchor_us=[0, 0], lead_us=0, timer_ppm=0)
    t["rx"].update(takeover_us=[0, 0], sample_ppm=0)


def test_full_round_and_receiver_indices(study):
    saved = deepcopy(study)
    report = assess(**study)
    assert study == saved
    assert report["source"] == "offline-t12"
    assert report["budget_fits"] and report["simulation_fits"]
    assert not report["hardware_verified"] and not report["authorized"]
    first, second = report["rounds"]
    assert (first["round_no"], second["round_no"]) == (1, 2)
    assert first["rx_timer_ticks"] == 49850
    assert first["guarded_window_us"] == [932, 7870]
    a, _, _, d2, b = first["events"]
    assert [e["id"] for e in first["events"]] == ["A", "D1", "V", "D2", "B"]
    assert a["occupancy_us"] == [987, 1513]
    assert d2["timer_ticks"] == 54490
    assert d2["latest_submit_ticks"] == 54690
    assert d2["callback_deadline_ticks"] == 54990
    assert d2["preamble_delta_us"] == [66, 354]
    assert b["headroom_us"][1] == 357
    assert min(g["spare_us"] for g in first["cross_tx"]) == 374


def test_swapping_targets_keeps_reference_on_same_board(study):
    # Change only the two targets and their associated physical positions.
    # Leader A sends A/V/B even when the follower owns the first slot.
    for src in (study["plan"], study["preview"]):
        a, b = src["tx_slots"]
        for key in ("device", "bs"):
            a[key], b[key] = b[key], a[key]
    events = assess(**study)["rounds"][0]["events"]
    assert [e["tx"] for e in events] == ["C5-A", "C5-B", "C5-A", "C5-A", "C5-A"]
    assert [(e["slot"], e["bs"]) for e in events if "slot" in e] == [
        ("s1", "B2"),
        ("s2", "B1"),
    ]
    study["plan"]["sync"]["leader"] = "C5-B"
    with pytest.raises(ValueError, match="预览"):
        assess(**study)


def test_nominally_legal_marker_gap_lost_to_cross_board_drift(study):
    first, second = study["rounds"]
    for item in (first, second):
        exact(item)
        item["clearance_us"] = 500
    assert assess(**study)["simulation_fits"]  # [3500,4000) + 500 ends at D2
    second["tx"]["C5-B"]["timer_ppm"] = 1
    # A single ppm also accumulates during the 50-ms pre-window delay.
    result = assess(**study)
    assert result["rounds"][0]["budget_fits"]
    assert result["rounds"][1]["issues"] == [
        {"code": "SLOT_CONFLICT", "events": ["V", "D2"], "short_us": 1}
    ]
    assert not result["budget_fits"] and not result["simulation_fits"]
    assert all(r["simulation"] == "inhibit" for r in result["rounds"][1]["events"])


def test_frame_and_driver_limits_are_independent(study):
    first, second = study["rounds"]
    exact(first)
    first["tx"]["C5-B"]["callback_us"] = 450
    first["poll_lag_us"] = {"D2": 50}
    second["tx"]["C5-B"]["callback_us"] = 501
    report = assess(**study)
    event = report["rounds"][0]["events"][3]
    assert event["latest_submit_ticks"] == event["timer_ticks"] + 50
    assert event["simulation"] == "within_budget"
    assert report["rounds"][1]["issues"] == [
        {"code": "CALLBACK_BUDGET", "events": ["D2"], "short_us": 1}
    ]
    # Even a fast driver callback does not prove the frame cleared the slot.
    first["tx"]["C5-B"].update(callback_us=100, clear_us=1001)
    result = assess(**study)["rounds"][0]
    assert result["issues"] == [
        {"code": "FRAME_BUDGET", "events": ["D2"], "short_us": 1}
    ]
    assert result["events"][3]["latest_submit_ticks"] is None


def test_slot_jitter_widens_both_ends_before_air_and_guard_check(study):
    # Keep software deadlines independent of the additional RF uncertainty.
    for item in study["rounds"]:
        exact(item)
        item["clearance_us"] = 500
    for cfg in [study["plan"], study["preview"]]:
        cfg["tx_slots"][1]["jitter_us"] = 10
    result = assess(**study)["rounds"][0]
    d2 = result["events"][3]
    assert d2["occupancy_us"] == [4490, 5510]
    assert d2["preamble_delta_us"] == [0, 250]
    assert d2["latest_submit_ticks"] == 54700
    assert result["issues"] == [
        {"code": "SLOT_CONFLICT", "events": ["V", "D2"], "short_us": 10}
    ]


def test_late_dispatch_never_retries_or_moves_another_board(study):
    first, second = study["rounds"]
    first["poll_lag_us"] = {"D1": 201}
    second["poll_lag_us"] = {"D1": 200, "D2": 201}
    report = assess(**study)
    assert report["budget_fits"] and not report["simulation_fits"]
    a, b = report["rounds"]
    assert a["issues"] == [{"code": "MISSED_DEADLINE", "events": ["D1"], "short_us": 1}]
    assert [r["simulation"] for r in a["events"]] == [
        "within_budget",
        "missed",
        "local_stop",
        "within_budget",
        "local_stop",
    ]
    assert [r["simulation"] for r in b["events"]] == [
        "within_budget",
        "within_budget",
        "within_budget",
        "missed",
        "within_budget",
    ]
    assert [r["timer_ticks"] for r in a["events"]] == [
        r["timer_ticks"] for r in b["events"]
    ]


def test_zero_prefix_or_suffix_erosion_and_exact_twenty_msa(study):
    first, second = study["rounds"]
    for item in (first, second):
        exact(item)
        item["rx"]["valid_range"] = [0, 170000]
    assert assess(**study)["budget_fits"]
    first["rx"]["valid_range"][0] = 1
    second["rx"]["valid_range"][1] -= 1
    a, b = assess(**study)["rounds"]
    assert a["issues"] == [{"code": "RX_HEAD", "events": ["A"], "short_us": 1}]
    assert b["issues"] == [{"code": "RX_TAIL", "events": ["B"], "short_us": 1}]
    first["rx"]["valid_range"] = [100000, 120000]
    assert "NO_COMMON_WINDOW" in {
        i["code"] for i in assess(**study)["rounds"][0]["issues"]
    }


def test_preamble_error_bound_in_original_s31_sample_clock(study):
    first, second = study["rounds"]
    for item in (first, second):
        exact(item)
        item["tx"]["C5-B"]["arrival_us"] = [60, 200]
    second["rx"]["sample_ppm"] = 1
    a, b = assess(**study)["rounds"]
    assert a["budget_fits"] and a["events"][3]["preamble_delta_us"] == [60, 400]
    assert b["issues"] == [{"code": "PREAMBLE_OFFSET", "events": ["D2"], "short_us": 1}]


def test_pair_overlap_includes_nonadjacent_frames_and_reversed_clock(study):
    first = study["rounds"][0]
    exact(first)
    first["tx"]["C5-B"]["anchor_us"] = [-3500, -3500]
    result = assess(**study)["rounds"][0]
    bad = {tuple(i["events"]) for i in result["issues"] if i["code"] == "SLOT_CONFLICT"}
    assert bad == {("A", "D2"), ("D1", "D2"), ("V", "D2")}
    assert not result["simulation_fits"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["rounds"].pop(),
        lambda d: d["rounds"][1].update(round_no=1),
        lambda d: d["rounds"][0]["tx"].pop("C5-B"),
        lambda d: d["rounds"][0]["rx"].update(device="C5-A"),
        lambda d: d["rounds"][0]["rx"].update(sample_ppm=True),
        lambda d: d["rounds"][0]["rx"].update(valid_range=[0, 179457]),
        lambda d: d["rounds"][0]["tx"]["C5-B"].update(anchor_us=[2, 1]),
        lambda d: d["rounds"][0]["tx"]["C5-A"].update(arrival_us=[240, 301]),
        lambda d: d["rounds"][0]["tx"]["C5-A"].pop("clear_us"),
        lambda d: d["rounds"][0].update(poll_lag_us={"D3": 2}),
        lambda d: d["plan"]["tx_slots"][1].update(device="C5-A"),
        lambda d: d["plan"]["tx_slots"][1].update(bs="B1"),
        lambda d: d["plan"]["tx_slots"][1].update(start_us=4400),
        lambda d: d["plan"]["tx_slots"][0].update(count=2),
        lambda d: d["plan"]["sync"].update(required="aligned"),
        lambda d: d["plan"]["capture"].update(interval="minimum", interval_us=10000),
        lambda d: d["plan"].update(center_hz=2412000000),
        lambda d: d["preview"]["boards"][0].update(model="S31"),
        lambda d: d["preview"]["boards"][0].update(application="iq"),
        lambda d: d["preview"]["tx_slots"][1].update(start_us=4600),
    ],
)
def test_invalid_or_ambiguous_input_is_not_silently_downgraded(study, change):
    change(study)
    with pytest.raises(ValueError):
        assess(**study)


def test_offline_cli_exits_for_clock_conflict_not_authorization(tmp_path, capsys):
    assert main(["--example"]) == 0
    data = json.loads(capsys.readouterr().out)
    f = tmp_path / "two.json"
    f.write_text(json.dumps(data), encoding="utf8")
    assert main([str(f)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["authorized"]
    data["rounds"][1]["clearance_us"] = 1000
    f.write_text(json.dumps(data), encoding="utf8")
    assert main([str(f)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert (
        report["rounds"][0]["simulation_fits"]
        and not report["rounds"][1]["simulation_fits"]
    )
    f.write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit) as e:
        main([str(f)])
    assert e.value.code == 2
