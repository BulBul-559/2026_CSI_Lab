"""IQ-03 offline safety and signal checks. No USB, network or production data."""

from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest

from csi_lab.hardware.iq_sync import (
    Anchor,
    Clock32,
    RoundReservation,
    SyncBoard,
    authorize_group,
    simulate_round,
)
from csi_lab.http import Problem
from csi_lab.signal.iq_sync import align_markers, assess_round, locate_marker
from tools.acceptance.iq_sync import observations, scenario


def test_tick_wrap_out_of_order_and_reboot():
    clock = Clock32("boot")
    assert clock.extend("boot", 2**32 - 5) == 2**32 - 5
    assert clock.extend("boot", 100) == 2**32 + 100
    for boot, tick in [("boot", 99), ("boot", 100 + 2**31), ("other", 104)]:
        with pytest.raises(ValueError):
            clock.extend(boot, tick)
    assert clock.extend("boot", 105) == 2**32 + 105


def reserve():
    key = b"x" * 32
    reservation = RoundReservation(
        "run", "hash", 1, 22, "leader", (("leader", "1"), ("rx", "2")), 5000, 9000
    )
    boards = {d: SyncBoard(d, b, key) for d, b in reservation.members}
    for board in boards.values():
        assert board.reserve(
            reservation, earliest_us=1000, latest_us=2000, lease_end_us=17000
        )
        assert not board.issue(1500)
    return reservation, boards, key


def test_unauthorized_wrong_anchor_cross_round_and_repeated_commands():
    r, boards, key = reserve()
    leader, rx = boards["leader"], boards["rx"]
    assert not rx.lock(Anchor(r, r.tag(key)), 1100, 1101)
    for board in boards.values():
        assert board.ready(takeover_us=300, uncertainty_us=2, tolerance_us=20)
    assert authorize_group(r, boards, {"rx": 500, "leader": 510})
    assert not authorize_group(r, boards, {"rx": 500, "leader": 510})
    assert not rx.issue(1200)
    frame = leader.issue(1200)
    assert frame and not leader.issue(1201)
    for changed in [
        replace(r, round_no=2),
        replace(r, challenge="old"),
        replace(r, sequence=21),
        replace(r, leader="rx"),
        replace(r, plan_hash="other"),
        replace(r, run_id="other"),
    ]:
        assert not rx.lock(Anchor(changed, changed.tag(key)), 1200, 1201)
    assert not rx.lock(Anchor(r, b"invalid"), 1200, 1201)
    assert not rx.lock(frame, 999, 1001)
    assert rx.lock(frame, 1210, 1215)
    assert not rx.lock(frame, 1220, 1225)
    assert rx.target_us == 6210 and rx.timer_us == 5910
    assert not rx.start(5909) and rx.start(5910) and not rx.start(5910)
    rx.expire(15210)
    assert rx.state == "finished" and not rx.start(5910)
    assert not rx.reserve(r, earliest_us=1000, latest_us=2000, lease_end_us=17000)


def test_training_and_deadlines_fail_closed():
    r, boards, _ = reserve()
    assert not boards["rx"].ready(takeover_us=5100, uncertainty_us=10, tolerance_us=5)
    assert boards["leader"].ready(takeover_us=100, uncertainty_us=2, tolerance_us=10)
    assert not authorize_group(r, boards, {"rx": 100, "leader": 100})
    assert (
        boards["rx"].reason == "CLOCK_UNSTABLE"
        and boards["leader"].reason == "GROUP_NOT_READY"
    )
    assert not boards["leader"].issue(1000)
    for device, boot, end in [("leader", "other", 17000), ("rx", "2", 15999)]:
        with pytest.raises(ValueError):
            SyncBoard(device, boot, b"x" * 32).reserve(
                r, earliest_us=1000, latest_us=2000, lease_end_us=end
            )


def test_known_marker_correlation_and_independent_residual():
    rng = np.random.default_rng(15)
    waveform = rng.choice([1, -1, 1j, -1j], 128)
    noise = 0.02 * (rng.normal(size=1000) + 1j * rng.normal(size=1000))
    assert locate_marker(noise, waveform)["index"] is None
    noise[350:478] += waveform * (1 + 1j)
    assert locate_marker(noise, waveform)["index"] == 350
    noise[700:828] += waveform
    result = locate_marker(noise, waveform)
    assert result["ambiguous"] and result["index"] is None
    marks = {"A": 20000, "V": 70000, "B": 140000}
    shifted = {k: v * 1.00002 + 13 for k, v in marks.items()}
    estimate = align_markers(marks, shifted)
    assert estimate["verified"] and estimate["offset_samples"] == pytest.approx(13)
    assert estimate["drift_ppm"] == pytest.approx(20)
    shifted["V"] += 4
    bad = align_markers(marks, shifted)
    assert not bad["verified"] and bad["scale"] == estimate["scale"]
    assert bad["validation_residual_samples"] == pytest.approx(4)
    with pytest.raises(ValueError):
        align_markers(marks, {"A": 0, "B": 10})


@pytest.mark.parametrize("case", ["A", "B"])
def test_same_event_requires_complete_independent_evidence(case):
    plan, preview = scenario(case)
    for board in preview["boards"]:
        assert board["application"] == ("iq" if "rx" in board["roles"] else "csi")
    receipt = simulate_round(plan, preview)
    streams = observations(receipt)
    result = assess_round(receipt, streams)
    assert receipt["source"] == "synthetic" and not receipt["hardware_verified"]
    assert result["passed"] and result["same_event"] and result["aligned"]
    assert 179000 <= result["common_samples"] <= 179456
    if case == "B":
        assert streams["S31"]["sample_count"] == 8257536
    key = next(iter(streams))
    bad = deepcopy(streams)
    bad[key]["observations"][2]["first"] += 20  # Independent V only.
    failed = assess_round(receipt, bad)
    assert failed["same_event"] and not failed["aligned"] and not failed["passed"]
    assert assess_round({**receipt, "required": "same_event"}, bad)["passed"]
    for change in (
        {"boot_id": "old"},
        {"complete": False},
        {"round_id": "wrong"},
        {"sample_count": 100},
    ):
        bad = deepcopy(streams)
        bad[key].update(change)
        assert not assess_round(receipt, bad)["same_event"]
    for change in (
        {"confidence": 0.01},
        {"event_id": "foreign"},
        {"ambiguous": True},
        {"end": 45000},
    ):
        bad = deepcopy(streams)
        bad[key]["observations"][1].update(change)
        assert not assess_round(receipt, bad)["same_event"]
    assert not assess_round(receipt, {})["passed"]
    assert not assess_round({**receipt, "authorized": False}, streams)["passed"]
    assert not assess_round(simulate_round(plan, preview, 2), streams)["passed"]


def test_negative_controls_have_no_false_trigger_or_replay():
    plan, preview = scenario("A")
    for fault in (
        "silent",
        "missing",
        "forged",
        "delay",
        "offline",
        "late",
        "duplicate",
    ):
        key = "S31" if fault == "silent" else "C5-B"
        receipt = simulate_round(plan, preview, faults={key: fault})
        passed = fault == "duplicate"
        assert assess_round(receipt, observations(receipt))["passed"] == passed
        assert receipt["receivers"]["C5-B"]["triggered"] == passed
        if fault in ("silent", "offline"):
            assert all(e["air_us"] is None for e in receipt["events"])
        assert sum(e["kind"] == "target" for e in receipt["events"]) == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_dual_tx_does_not_slide_overrun_to_next_slot(reverse):
    plan, preview = scenario("C", 2, reverse)
    r = simulate_round(plan, preview, 1, busy_us={"s1": 400})
    e1, e2 = [e for e in r["events"] if e["kind"] == "target"]
    assert e1["tx"] == ("C5-B" if reverse else "C5-A")
    assert e1["air_us"] == 2400 and e2["air_us"] == 4500 and e1["tx"] != e2["tx"]
    assert assess_round(r, observations(r))["passed"]
    r2 = simulate_round(plan, preview, 2, busy_us={"s1": 501})
    assert r2["round_id"] != r["round_id"]
    e1, e2 = [e for e in r2["events"] if e["kind"] == "target"]
    assert e1["status"] == "TX_SLOT_OVERRUN" and e1["air_us"] is None
    assert e2["status"] == "sent" and e2["air_us"] == 4500
    assert not assess_round(r2, observations(r2))["passed"]
    with pytest.raises(ValueError):
        simulate_round(plan, preview, 3)
    plan["tx_slots"][0]["start_us"] = 900
    with pytest.raises(Problem, match="IQ_SLOT_WINDOW"):
        simulate_round(plan, preview)
