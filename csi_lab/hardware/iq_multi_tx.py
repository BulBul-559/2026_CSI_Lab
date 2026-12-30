"""T12 offline cross-board timing budget, never a radio command or authorization.

One C5 sends the reference and all three markers. Each C5 has one target
slot. The S31 is the *only* observer. Times printed in occupancy_us are
relative to D after a common physical reference. Local timer offsets are
only meaningful on the named board and relative to its own anchor proxy.

Every bound is a user hypothesis. In particular the completion callback
cannot supply either the RF-arrival or RF-clearance bound. Input intervals
are closed; valid sample and reserved transmission ranges are half-open.
"""

from fractions import Fraction
from itertools import combinations
from math import ceil, floor
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..http import Body, Problem
from ..iq_plans import FRAMES_US, GUARD_US, PROFILES, Plan, check_source, timeline
from .iq_anchor import DELAY_US, PAIRS, RATE, _schedule, window_us

PPM = 1_000_000
Us = Annotated[int, Field(ge=0, lt=DELAY_US)]
Ppm = Annotated[int, Field(ge=0, lt=PPM)]
Offset = Annotated[int, Field(gt=-DELAY_US, lt=DELAY_US)]


class Clock(Body):
    # Signed offset of the board's own reference observation relative to
    # the common physical reference, including ingress/proxy uncertainty.
    anchor_us: list[Offset] = Field(min_length=2, max_length=2)
    lead_us: Us
    timer_ppm: Ppm

    def bound(self, ticks, late):
        # Fast local clocks fire early. Drift includes the pre-window D.
        sign = -1 if late else 1
        return (
            self.anchor_us[int(late)]
            + Fraction(ticks * PPM, PPM + sign * self.timer_ppm)
            - DELAY_US
        )


class Sender(Clock):
    # From local submit: callback in local ticks; RF preamble arrival and
    # observed end at the S31 in common microseconds. Includes CSMA delay.
    callback_us: Us
    arrival_us: list[Us] = Field(min_length=2, max_length=2)
    clear_us: Us


class Listener(Clock):
    # From the timer firing until raw sample 0, in common microseconds.
    device: str
    takeover_us: list[Us] = Field(min_length=2, max_length=2)
    sample_ppm: Ppm
    valid_range: list[int] = Field(min_length=2, max_length=2)

    def zero(self, late):
        return self.bound(DELAY_US - self.lead_us, late) + self.takeover_us[int(late)]

    def valid(self):
        # The receiver may lose a prefix or suffix; keep the original indices.
        def elapsed(index, sign):
            return Fraction(index * PPM**2, RATE * (PPM + sign * self.sample_ppm))

        first, end = self.valid_range
        return (
            self.zero(True) + elapsed(first, -1) + GUARD_US,
            self.zero(False) + elapsed(end, 1) - GUARD_US,
        )

    def preamble_error(self, earliest, latest, target):
        bounds = [
            (air - self.zero(late)) * Fraction(PPM + sign * self.sample_ppm, PPM)
            - target
            for air, late in ((earliest, True), (latest, False))
            for sign in (-1, 1)
        ]
        return [floor(min(bounds)), ceil(max(bounds))]


class Timing(Body):
    round_no: int = Field(ge=1)
    tx: dict[str, Sender]
    rx: Listener
    clearance_us: Us
    # Optional single local dispatch opportunity after a target (in ticks).
    poll_lag_us: dict[Literal["A", "D1", "V", "D2", "B"], Us] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def ordered(self):
        first, end = self.rx.valid_range
        if (
            not (0 <= first < end <= PAIRS)
            or self.rx.takeover_us[0] > self.rx.takeover_us[1]
        ):
            raise ValueError("接收有效范围或启动延迟上下界不符")
        if any(t.anchor_us[0] > t.anchor_us[1] for t in [*self.tx.values(), self.rx]):
            raise ValueError("锚时间上下界不符")
        if any(
            not (s.arrival_us[0] <= s.arrival_us[1] < s.clear_us and s.callback_us > 0)
            for s in self.tx.values()
        ):
            raise ValueError("须分别给出驱动回调、空口前导与帧尾界限")
        return self


def _events(plan, preview):
    check_source(plan)
    slots = plan.tx_slots
    tx = {slot.device for slot in slots}
    sites = {slot.bs for slot in slots}
    leader = plan.sync.leader
    if not (
        plan.source == "scheduled"
        and leader in tx
        and plan.sync.required == "same_event"
        and "tx_origin" not in plan.sync.model_fields_set
        and len(slots) == len(tx) == len(sites) == 2
        and len(plan.rx) == 1
        and plan.control_path == plan.data_path == "wired"
        and plan.capture.interval == "after_drain"
        and plan.capture.interval_us == 0
        and (plan.frequencies_hz or [plan.center_hz])
        == [plan.center_hz]
        == [2462000000]
        and plan.rx[0].profile == "s31-iq8-20m-179456"
        and plan.rx[0].device not in tx
        and all(s.frame == "test-he20" and s.count == 1 for s in slots)
    ):
        raise ValueError(
            "需要有线 CH11 双 C5 各发一帧、独立 BS、S31 单收短窗和逐轮回读"
        )
    rx = plan.rx[0]
    window = window_us(PAIRS)
    markers = timeline(plan, window, sites)
    _schedule([s.start_us for s in slots])
    boards = preview.get("boards")
    if (
        not isinstance(boards, list)
        or len(boards) != 3
        or not all(isinstance(b, dict) for b in boards)
    ):
        raise ValueError("预览缺少三块板")
    by_id = {b.get("device_id"): b for b in boards}
    bound = [b["physical_id"] for b in boards if b.get("physical_id")]
    if not (
        by_id.keys() == tx | {rx.device}
        and len(set(bound)) == len(bound)
        and all(
            b.get("model") == ("S31" if key == rx.device else "C5")
            and b.get("application") == ("iq" if key == rx.device else "csi")
            and b.get("roles")
            == (
                ["rx"]
                if key == rx.device
                else ["reference", "tx"]
                if key == leader
                else ["tx"]
            )
            for key, b in by_id.items()
        )
        and preview.get("profiles") == {rx.role: PROFILES[rx.profile]}
        and preview.get("tx_slots") == plan.model_dump()["tx_slots"]
        and preview.get("markers") == markers
        and preview.get("rounds") == plan.capture.rounds
        and preview.get("guard_us") == GUARD_US
        and preview.get("common_window_us") == window
        and preview.get("frame_us") == {"test-he20": FRAMES_US["test-he20"]}
        and preview.get("frequencies_hz") == [plan.center_hz]
    ):
        raise ValueError("本轮发射顺序、锚身份、板卡或时间轴与预览不符")
    events = [dict(m, tx=leader, jitter_us=0) for m in markers]
    events.extend(
        {
            "id": f"D{i}",
            "slot": s.id,
            "tx": s.device,
            "bs": s.bs,
            "start_us": s.start_us,
            "budget_us": s.budget_us,
            "jitter_us": s.jitter_us,
        }
        for i, s in enumerate(slots, 1)
    )
    return sorted(events, key=lambda e: e["start_us"])


def _round(events, t):
    rx = t.rx
    head, tail = rx.valid()
    first, end = ceil(head), floor(tail)
    rows = []
    issues = []

    def margin(label, value, *keys):
        if value < 0:
            issues.append(
                {"code": label, "events": list(keys), "short_us": ceil(-value)}
            )

    margin("NO_COMMON_WINDOW", end - first - 1)
    for event in events:
        tx = t.tx[event["tx"]]
        key, start, jitter = event["id"], event["start_us"], event["jitter_us"]
        timer = DELAY_US - tx.lead_us + start
        if timer - jitter <= 0:
            raise ValueError("发射定时点早于本地参考")
        budget = event["budget_us"]
        # Cap both dispatch and callback against the same nominal timer.
        # Never use ACK latency to estimate the time of the last RF sample.
        clear_ticks = ceil(Fraction(tx.clear_us * (PPM + tx.timer_ppm), PPM))
        latest = min(200, 500 - tx.callback_us, budget - clear_ticks)
        margin("CALLBACK_BUDGET", 500 - tx.callback_us, key)
        margin("FRAME_BUDGET", budget - clear_ticks, key)
        left = tx.bound(timer - jitter, False)
        right = tx.bound(timer + budget + jitter, True)
        margin("RX_HEAD", floor(left) - first, key)
        margin("RX_TAIL", end - ceil(right), key)
        air = rx.preamble_error(
            left + tx.arrival_us[0],
            tx.bound(timer + jitter + max(0, latest), True) + tx.arrival_us[1],
            start,
        )
        margin("PREAMBLE_OFFSET", 400 - max(abs(x) for x in air), key)
        rows.append(
            {
                **event,
                "timer_ticks": timer,
                "latest_submit_ticks": timer + latest if latest >= 0 else None,
                "callback_deadline_ticks": timer + 500,
                "occupancy_us": [floor(left), ceil(right)],
                "headroom_us": [floor(left) - first, end - ceil(right)],
                "preamble_delta_us": air,
            }
        )

    # Check every pair in nominal order. Sorting by predicted start here
    # would hide a swap when the two boards have different reference biases.
    gaps = []
    for a, b in combinations(rows, 2):
        # Two events of the same board share both origin and timer. The
        # planner already checked them in local ticks. Applying two opposite
        # reference errors to a shared anchor would invent a collision.
        if a["tx"] == b["tx"]:
            continue
        gap = b["occupancy_us"][0] - a["occupancy_us"][1]
        margin("SLOT_CONFLICT", gap - t.clearance_us, a["id"], b["id"])
        gaps.append(
            {
                "events": [a["id"], b["id"]],
                "gap_us": gap,
                "spare_us": gap - t.clearance_us,
            }
        )

    # A simulated late wake-up is not a new slot. Without an in-window
    # control link a different board cannot be assumed to hear a cancellation.
    safe = not issues
    stopped = set()
    for event in rows:
        tx, key = event["tx"], event["id"]
        lag = t.poll_lag_us.get(key, 0)
        if not safe:
            outcome = "inhibit"
        elif tx in stopped:
            outcome = "local_stop"
        elif event["timer_ticks"] + lag > event["latest_submit_ticks"]:
            outcome = "missed"
            margin(
                "MISSED_DEADLINE",
                event["latest_submit_ticks"] - event["timer_ticks"] - lag,
                key,
            )
            stopped.add(tx)
        else:
            outcome = "within_budget"
        event.update(poll_lag_us=lag, simulation=outcome)
    return {
        "round_no": t.round_no,
        "guarded_window_us": [first, end],
        "rx_timer_ticks": DELAY_US - rx.lead_us,
        "events": rows,
        "cross_tx": gaps,
        "issues": issues,
        "budget_fits": safe,
        "simulation_fits": not issues,
    }


def assess(plan: dict, preview: dict, rounds: list[dict]) -> dict:
    """Analyze only the planned topology. Never access a Hub, port or replay."""
    if not isinstance(preview, dict) or not isinstance(rounds, list):
        raise TypeError("缺少预览或逐轮时间预算")
    plan = Plan.model_validate(plan)
    try:
        events = _events(plan, preview)
    except Problem as exc:
        raise ValueError(exc.error["message"]) from exc
    if len(rounds) != plan.capture.rounds:
        raise ValueError("每一轮都需要独立预算，不能跳轮或自动复用")
    results = []
    for i, item in enumerate(rounds, 1):
        t = Timing.model_validate(item)
        if (
            t.round_no != i
            or t.rx.device != plan.rx[0].device
            or t.tx.keys() != {e["tx"] for e in events}
        ):
            raise ValueError("各轮须按顺序逐一指定所有板卡的预算")
        results.append(_round(events, t))
    return {
        "source": "offline-t12",
        "hardware_verified": False,
        "authorized": False,
        "reference": plan.sync.leader,
        "receiver": plan.rx[0].device,
        "delay_us": DELAY_US,
        "budget_fits": all(r["budget_fits"] for r in results),
        "simulation_fits": all(r["simulation_fits"] for r in results),
        "rounds": results,
    }
