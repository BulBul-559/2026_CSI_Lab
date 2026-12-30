"""Offline reference protocol model. No driver, transport or wall-clock sleeps.

Reservations stand in for authenticated per-device management messages. Local
times are independent extended microsecond ticks, never host timestamps.
"""

import hmac
import json
from dataclasses import asdict, dataclass, field
from secrets import token_bytes, token_hex


class Clock32:
    """Extend a sampled 32-bit tick. Resynchronize after reset or half-range gap."""

    def __init__(self, boot_id):
        self.boot_id = boot_id
        self.last = None

    def extend(self, boot_id: str, tick: int) -> int:
        if boot_id != self.boot_id or not 0 <= tick < 2**32:
            raise ValueError("时钟来源已变化或读数越界")
        if self.last is None:
            self.last = tick
        else:
            delta = (tick - self.last) % 2**32
            if delta >= 2**31:
                raise ValueError("时钟倒退或间隔过大")
            self.last += delta
        return self.last


@dataclass(frozen=True)
class RoundReservation:
    run_id: str
    plan_hash: str
    round_no: int
    sequence: int
    leader: str
    members: tuple[tuple[str, str], ...]  # physical device, boot ID
    delay_us: int
    window_us: int
    challenge: str = field(default_factory=lambda: token_hex(16))

    def __post_init__(self):
        members = dict(self.members)
        if not (
            self.run_id
            and self.plan_hash
            and self.challenge
            and self.round_no > 0
            and self.sequence > 0
            and self.leader in members
            and len(members) == len(self.members)
            and all(k and v for k, v in self.members)
            and 0 < self.delay_us < 2**31
            and 0 < self.window_us < 2**31
        ):
            raise ValueError("无效轮次或成员")

    def tag(self, key: bytes) -> bytes:
        if len(key) < 32:
            raise ValueError("缺少参考认证密钥")
        payload = json.dumps(
            asdict(self), sort_keys=True, separators=(",", ":")
        ).encode()
        return hmac.digest(key, b"CSI-Lab/IQ/offline-anchor/v1\0" + payload, "sha256")


@dataclass(frozen=True)
class Anchor:
    reservation: RoundReservation
    tag: bytes


class SyncBoard:
    """One armed reservation per instance. Neither retry nor refresh can re-arm it."""

    def __init__(self, device, boot_id, key):
        self.device = device
        self.boot_id = boot_id
        self._key = key
        self.state = "idle"
        self.reservation = None
        self.ref_us = self.timer_us = self.target_us = None
        self.reason = None

    def reserve(self, reservation, *, earliest_us, latest_us, lease_end_us):
        if self.state != "idle":
            return self.reservation == reservation and self.state in (
                "reserved",
                "ready",
            )
        if dict(reservation.members).get(self.device) != self.boot_id or not (
            0 <= earliest_us <= latest_us
            and latest_us + reservation.delay_us + reservation.window_us <= lease_end_us
            and lease_end_us - earliest_us < 2**31
        ):
            raise ValueError("设备启动标识不符或租约不足")
        self.reservation = reservation
        self.earliest = earliest_us
        self.latest = latest_us
        self.lease_end = lease_end_us
        self.state = "reserved"
        return True

    def stop(self, reason="CANCELLED"):
        if self.state not in ("stopped", "finished"):
            self.state, self.reason = "stopped", reason
        return False

    def ready(self, *, takeover_us, uncertainty_us, tolerance_us):
        if self.state != "reserved":
            return False
        if not (
            0 <= uncertainty_us <= tolerance_us
            and takeover_us >= 0
            and takeover_us + uncertainty_us < self.reservation.delay_us
        ):
            return self.stop("CLOCK_UNSTABLE")
        self.takeover = takeover_us
        self.uncertainty = uncertainty_us
        self.state = "ready"
        return True

    def issue(self, local_us):
        """Leader uses its calibrated local estimate of airtime, once only."""
        r = self.reservation
        if self.state != "authorized" or r.leader != self.device:
            return None
        anchor = Anchor(r, r.tag(self._key))
        if not self.lock(anchor, local_us, local_us):
            return None
        return anchor

    def lock(self, anchor: Anchor, reference_us, now_us):
        if self.state != "authorized":
            return False
        if now_us > self.latest:
            return self.stop("REF_MISSED")
        if (
            self.reservation != anchor.reservation
            or not self.earliest <= reference_us <= now_us
            or not hmac.compare_digest(self.reservation.tag(self._key), anchor.tag)
        ):
            return False
        target = reference_us + self.reservation.delay_us
        if now_us + self.uncertainty >= target - self.takeover:
            return self.stop("TAKEOVER_LATE")
        self.ref_us = reference_us
        self.target_us = target
        self.timer_us = target - self.takeover
        self.state = "locked"
        return True

    def start(self, local_us):
        if self.state != "locked" or local_us < self.timer_us:
            return False
        if local_us - self.timer_us > self.uncertainty:
            return self.stop("TAKEOVER_LATE")
        self.state = "active"
        return True

    def expire(self, local_us):
        if self.state in ("reserved", "ready", "authorized") and local_us > self.latest:
            self.stop("REF_MISSED")
        elif self.state == "locked" and local_us > self.timer_us + self.uncertainty:
            self.stop("TAKEOVER_LATE")
        elif self.state == "active" and local_us >= min(
            self.lease_end, self.target_us + self.reservation.window_us
        ):
            self.state = "finished"


def authorize_group(reservation, boards, local_times):
    """Validate every READY before choosing the leader as the final grant."""
    required = dict(reservation.members)
    if not (
        required.keys() == boards.keys() == local_times.keys()
        and all(
            b.state == "ready"
            and b.reservation == reservation
            and b.device == key
            and b.boot_id == required[key]
            and 0 <= local_times[key] <= b.latest
            for key, b in boards.items()
        )
    ):
        for board in boards.values():
            if board.reservation == reservation and board.state in (
                "reserved",
                "ready",
            ):
                board.stop("GROUP_NOT_READY")
        return False
    for key in sorted(boards, key=lambda k: k == reservation.leader):
        boards[key].state = "authorized"
    return True


def _dispatch(reservation, plan, preview, boards, busy_us):
    events = []

    def enqueue(kind, label, seq, tx, start, deadline, duration):
        board = boards[tx]
        lag = busy_us.get(label, 0) if kind == "target" else 0
        if lag < 0:
            raise ValueError("介质等待时间必须非负")
        actual = start + lag
        status = "sent"
        if board.state != "active":
            status = "REF_MISSED"
        elif actual + duration > min(deadline, reservation.window_us):
            status = "TX_SLOT_OVERRUN"
        events.append(
            {
                "event_id": f"{reservation.challenge}/{kind}/{tx}/{label}/{seq}",
                "tx": tx,
                "kind": kind,
                "label": label,
                "sequence": seq,
                "start_us": start,
                "duration_us": duration,
                "end_deadline_us": deadline,
                "status": status,
                "air_us": actual if status == "sent" else None,
                "source": "synthetic",
            }
        )

    for marker in preview["markers"]:
        t = marker["start_us"]
        duration = marker["budget_us"]
        enqueue(
            "marker", marker["id"], 1, reservation.leader, t, t + duration, duration
        )
    for slot in plan.tx_slots:
        for n in range(slot.count):
            enqueue(
                "target",
                slot.id,
                n + 1,
                slot.device,
                slot.start_us + n * slot.spacing_us,
                slot.start_us + slot.budget_us,
                preview["frame_us"][slot.frame],
            )
    return sorted(events, key=lambda e: e["start_us"])


def simulate_round(
    plan, preview, round_no=1, *, run_id="offline", faults=None, busy_us=None
):
    """Exercise one compiled active plan on fresh synthetic devices only.

    Not registered as a capture driver. Faults are keyed by device ID and
    injected before the simulated callbacks. All data returned is synthetic.
    """
    from ..iq_plans import FRAMES_US, PROFILES, Plan, check_source, timeline

    plan = Plan.model_validate(plan)
    check_source(plan)
    if plan.source != "scheduled" or not 1 <= round_no <= plan.capture.rounds:
        raise ValueError("仅支持有限轮次的已预览主动计划")
    receivers = {r.device: PROFILES[r.profile] for r in plan.rx}
    window = min(
        p["sample_count"] * 1_000_000 // p["sample_rate_hz"] for p in receivers.values()
    )
    sites = {s.bs for s in plan.tx_slots}
    markers = timeline(plan, window, sites)
    leader = plan.sync.leader
    transmitters = {s.device for s in plan.tx_slots} | {leader}
    if plan.bridge:
        transmitters.add(plan.bridge)
    members = transmitters | receivers.keys()
    if (
        len(receivers) != len(plan.rx)
        or transmitters.intersection(receivers)
        or preview["rounds"] != plan.capture.rounds
        or preview["frequencies_hz"] != [plan.center_hz]
        or not any(
            b["device_id"] == leader and "reference" in b["roles"]
            for b in preview["boards"]
        )
        or preview["tx_slots"] != plan.model_dump()["tx_slots"]
        or preview["markers"] != markers
        or preview["common_window_us"] != window
        or any(
            preview["frame_us"][s.frame] != FRAMES_US[s.frame] for s in plan.tx_slots
        )
        or preview["profiles"] != {r.role: receivers[r.device] for r in plan.rx}
        or {b["device_id"] for b in preview["boards"]} != members
    ):
        raise ValueError("调度与预览不符")
    faults = faults or {}
    boots = {d: token_hex(8) for d in sorted(members)}
    key = token_bytes(32)
    reservation = RoundReservation(
        run_id,
        preview["plan_hash"],
        round_no,
        round_no,
        leader,
        tuple(boots.items()),
        delay_us=5000,
        window_us=max(
            (p["sample_count"] * 1_000_000 + p["sample_rate_hz"] - 1)
            // p["sample_rate_hz"]
            for p in receivers.values()
        ),
    )
    boards = {d: SyncBoard(d, b, key) for d, b in boots.items()}
    clocks = {d: Clock32(b) for d, b in boots.items()}
    times = {}
    for i, (d, b) in enumerate(boards.items()):
        # Arbitrary distinct local clocks, just before the 32-bit wrap.
        times[d] = clocks[d].extend(boots[d], 2**32 - (i + 1) * 100)
        t = times[d]
        b.reserve(
            reservation,
            earliest_us=t + 500,
            latest_us=t + 2000,
            lease_end_us=t + 8000 + reservation.window_us,
        )
        if faults.get(d) != "offline":
            b.ready(takeover_us=800 + i * 100, uncertainty_us=10, tolerance_us=50)
    authorized = authorize_group(reservation, boards, times)
    references = {
        d: c.extend(boots[d], (times[d] + 1000) % 2**32) for d, c in clocks.items()
    }
    anchor = None
    if authorized and faults.get(leader) != "silent":
        anchor = boards[leader].issue(references[leader])
    if anchor:
        for d, b in boards.items():
            fault = faults.get(d)
            if d != leader and fault != "missing":
                ref = references[d]
                frame = Anchor(reservation, b"invalid") if fault == "forged" else anchor
                b.lock(frame, ref, ref + (1200 if fault == "late" else 5))
                if fault == "duplicate":
                    b.lock(frame, ref, ref + 10)
            if b.state == "locked":
                b.start(b.timer_us + (100 if fault == "delay" else 0))
    for board in boards.values():
        if board.state != "active":
            board.expire(board.lease_end)
    events = _dispatch(reservation, plan, preview, boards, busy_us or {})
    for board in boards.values():
        board.expire(board.lease_end)
    return {
        "source": "synthetic",
        "hardware_verified": False,
        "run_id": run_id,
        "plan_hash": reservation.plan_hash,
        "round_no": round_no,
        "round_id": reservation.challenge,
        "authorized": authorized,
        "required": plan.sync.required,
        "expected_event_ids": [e["event_id"] for e in events],
        "events": events,
        "receivers": {
            d: {
                "sample_count": p["sample_count"],
                "sample_rate_hz": p["sample_rate_hz"],
                "boot_id": boots[d],
                "triggered": boards[d].state == "finished",
            }
            for d, p in receivers.items()
        },
        "boards": {
            d: {
                "state": b.state,
                "reason": b.reason,
                "boot_id": b.boot_id,
                "reference_us": b.ref_us,
                "timer_us": b.timer_us,
                "target_us": b.target_us,
                "time_source": "simulated_tx_proxy"
                if d == leader
                else "simulated_rx_anchor",
            }
            for d, b in boards.items()
        },
    }
