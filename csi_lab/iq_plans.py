"""Compile a bounded IQ experiment. Planning never acquires, switches or arms a board."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import plans
from .http import Body, Change, Label, Problem, command, read, require
from .layouts import layout_for, layout_hash
from .store import digest, encode, now, one, rows, uid

router = APIRouter(prefix="/iq")

# Planning candidates from IQ-04, not authorization for physical capture.
CENTERS = [2_412_000_000, 2_437_000_000, 2_462_000_000]
FREQUENCIES = {"C5": [*CENTERS, 5_785_000_000], "S31": CENTERS}
PROFILES = {
    key: {
        "id": key,
        "model": model,
        "format": "iq8",
        "sample_rate_hz": 20_000_000,
        "sample_count": count,
        "center_hz": FREQUENCIES[model],
        "hardware_verified": False,
    }
    for model, count in [("C5", 179_456), ("S31", 179_456), ("S31", 8_257_536)]
    for key in [f"{model.lower()}-iq8-20m-{count}"]
}

# IQ-03 example reservations in microseconds. Only for the offline planner.
GUARD_US = 1000
FRAMES_US = {"test-he20": 500}
MARKERS = [
    {"id": name, "start_us": start, "budget_us": 500}
    for name, start in (("A", 1000), ("V", 3500), ("B", 7000))
]


@router.get("/profiles")
def profiles(request: Request):
    with read(request):
        return {"items": list(PROFILES.values()), "frames": list(FRAMES_US)}


class Capture(Body):
    mode: Literal["snapshot"] = "snapshot"
    rounds: int = Field(default=1, ge=1, le=10000)
    interval: Literal["after_drain", "minimum", "strict"] = "after_drain"
    interval_us: int = Field(default=0, ge=0, le=86_400_000_000)
    storage_limit_bytes: int | None = Field(default=None, ge=1)


class Receiver(Body):
    role: Label
    device: Label
    location: Label
    profile: Label
    movement: Literal["fixed", "moving"] = "moving"


class Sync(Body):
    method: Literal["free", "radio_ref", "external"]
    required: Literal["none", "trigger", "same_event", "aligned"]
    leader: Label | None = None
    tx_origin: Literal["reference_callback"] | None = None


class TxSlot(Body):
    id: Label
    device: Label
    bs: Label
    start_us: int = Field(ge=0)
    budget_us: int = Field(gt=0)
    frame: Label
    count: int = Field(default=1, ge=1, le=100)
    spacing_us: int = Field(default=0, ge=0)
    jitter_us: int = Field(default=0, ge=0)


class Plan(Body):
    kind: Literal["iq"]
    source: Literal["listen", "scheduled"]
    center_hz: int = Field(gt=0)
    frequencies_hz: list[int] = Field(default_factory=list, max_length=32)
    capture: Capture
    rx: list[Receiver] = Field(min_length=1)
    sync: Sync
    tx_slots: list[TxSlot] = Field(default_factory=list, max_length=256)
    silence: Literal["full_session", "window"] | None = None
    control_path: Literal["wired", "wireless"] = "wired"
    data_path: Literal["wired", "wireless"] = "wired"
    bridge: Label | None = None


class Visit(plans.Visit):
    # IQ stations have no CSI pairing requirement.
    rx: list[plans.Placement] = Field(min_length=1)


class Experiment(Body):
    job_id: Label
    job_version: int = Field(ge=1)
    plan: Plan
    stations: list[Visit] | None = Field(default=None, min_length=1, max_length=10000)
    name: Label | None = None
    plan_hash: Label | None = None


def check_source(plan):
    sync = plan.sync
    wireless = "wireless" in (plan.control_path, plan.data_path)
    if plan.source == "listen":
        require(not plan.tx_slots, 422, "IQ_LISTEN_TX", "监听计划不能包含业务时隙")
        if plan.silence != "window":
            require(
                not wireless and sync.method != "radio_ref" and not sync.leader,
                422,
                "IQ_SILENCE",
                "全程静默要求有线控制和回读，不能使用无线参考",
            )
        require(
            (sync.method == "free" and sync.required == "none" and not sync.leader)
            or (
                sync.method == "external"
                and sync.required == "same_event"
                and not sync.leader
            )
            or (
                sync.method == "radio_ref"
                and sync.required == "trigger"
                and sync.leader
            ),
            422,
            "IQ_SYNC",
            "独立监听不承诺同步，窗外无线参考只提供共同触发，外部事件须后验确认",
        )
    else:
        require(plan.tx_slots, 422, "IQ_NO_TX", "主动测量至少需要一个 BS 发射时隙")
        require(
            plan.silence is None
            and sync.method == "radio_ref"
            and sync.leader
            and sync.required in ("same_event", "aligned"),
            422,
            "IQ_SYNC",
            "主动测量需无线参考源及同目标或对齐要求",
        )
    require(
        bool(plan.bridge) == wireless,
        422,
        "IQ_BRIDGE",
        "无线控制或回读时须指定桥接板，有线路径不设桥接板",
    )


def timeline(plan, window_us, sites):
    if plan.source == "listen":
        return []
    ids, devices = set(), {}
    end = GUARD_US
    for slot in plan.tx_slots:
        detail = {"slot": slot.id, "device": slot.device}
        require(slot.id not in ids, 422, "IQ_SLOT_DUPLICATE", "时隙编号重复", **detail)
        ids.add(slot.id)
        require(
            slot.bs in sites and devices.setdefault(slot.device, slot.bs) == slot.bs,
            422,
            "BAD_TX",
            "BS 不在当前布局或同一板卡在一轮内绑定了不同 BS",
            **detail,
        )
        frame = FRAMES_US.get(slot.frame)
        require(frame, 422, "IQ_FRAME", "未知帧模板", **detail)
        require(
            (slot.count == 1 or slot.spacing_us >= frame)
            and (slot.count - 1) * slot.spacing_us + frame <= slot.budget_us,
            422,
            "IQ_SLOT_LENGTH",
            "帧长、数量或间隔超出时隙预算",
            **detail,
        )
        start = slot.start_us - slot.jitter_us
        stop = slot.start_us + slot.budget_us + slot.jitter_us
        require(
            start >= GUARD_US and stop <= window_us - GUARD_US,
            422,
            "IQ_SLOT_WINDOW",
            "时隙含抖动超出共同采样窗或侵入保护区",
            **detail,
        )
        require(
            start >= end,
            422,
            "IQ_SLOT_OVERLAP",
            "时隙重叠或顺序错误，请调整时序或分轮",
            **detail,
        )
        end = stop
        for marker in MARKERS:
            t = marker["start_us"]
            require(
                stop <= t or start >= t + marker["budget_us"],
                422,
                "IQ_MARKER_CONFLICT",
                "时隙与公共标记冲突",
                marker=marker["id"],
                **detail,
            )
    return MARKERS


def bindings(cx, plan, frequencies):
    boards = {
        d["device_id"]: d
        for d in rows(cx, "SELECT device_id,model,physical_id FROM device")
    }
    roles = {}

    def add(key, role):
        board = boards.get(key)
        require(
            board
            and all(f in FREQUENCIES.get(board["model"], ()) for f in frequencies),
            422,
            "IQ_DEVICE",
            "未登记设备或不支持所选频率",
            device=key,
        )
        bound = roles.setdefault(
            key, {**board, "roles": [], "application": "iq" if role == "rx" else "csi"}
        )
        if role not in bound["roles"]:
            bound["roles"].append(role)
        return bound

    if plan.sync.leader:
        add(plan.sync.leader, "reference")
    if plan.bridge:
        add(plan.bridge, "bridge")
    for slot in plan.tx_slots:
        add(slot.device, "tx")
    receivers = {}
    for rx in plan.rx:
        require(
            rx.role not in receivers and rx.device not in roles,
            422,
            "IQ_ROLE_CONFLICT",
            "接收角色和设备须唯一且不能兼任发射、参考或桥接板",
            device=rx.device,
            role=rx.role,
        )
        board = add(rx.device, "rx")
        profile = PROFILES.get(rx.profile)
        require(
            profile and profile["model"] == board["model"],
            422,
            "IQ_PROFILE_UNSUPPORTED",
            "采样配置与接收板型号不匹配",
            device=rx.device,
            profile=rx.profile,
        )
        receivers[rx.role] = profile
    return list(roles.values()), receivers


def check_reference_clock(plan, boards):
    """Explicit opt-in for S31 TX. Never reinterpret previously published plans."""
    if "tx_origin" not in plan.sync.model_fields_set:
        return
    from .hardware.iq_anchor import _schedule

    leader = plan.sync.leader
    models = {b["device_id"]: b["model"] for b in boards}
    require(
        plan.sync.tx_origin == "reference_callback"
        and plan.source == "scheduled"
        and plan.control_path == plan.data_path == "wired"
        and plan.center_hz == 2462000000
        and plan.capture.rounds == 1
        and plan.capture.interval == "after_drain"
        and models.get(leader) == "S31"
        and len(plan.rx) == 2
        and all(
            models[r.device] == "C5" and r.profile == "c5-iq8-20m-179456"
            for r in plan.rx
        )
        and all(
            t.device == leader
            and t.count == 1
            and not t.jitter_us
            and t.frame == "test-he20"
            for t in plan.tx_slots
        ),
        422,
        "IQ_TX_ORIGIN",
        "S31 参考回调计时需要 CH11、有线单轮、S31 兼任唯一发射板和参考、双 C5 长窗及 HE20 单帧时隙",
    )
    try:
        _schedule([t.start_us for t in plan.tx_slots])
    except ValueError as exc:
        raise Problem(422, "IQ_TX_ORIGIN", str(exc)) from exc


def wireless_snapshot(inputs):
    """One candidate shape. This does not probe devices or authorize radio I/O."""
    p, schedule = inputs["plan"], inputs["schedule"]
    cap, sync = p["capture"], p["sync"]
    return (
        p["source"] == "listen"
        and p["control_path"] == p["data_path"] == "wireless"
        and p["silence"] == "window"
        and p["bridge"] is not None
        and sync["method"] == "free"
        and sync["required"] == "none"
        and not sync["leader"]
        and not p["tx_slots"]
        and cap["mode"] == "snapshot"
        and cap["interval"] == "after_drain"
        and cap["interval_us"] == 0
        and cap["rounds"] == 1
        and p["center_hz"] == 2_462_000_000
        and schedule["frequencies_hz"] == [p["center_hz"]]
        and len(p["rx"]) == 1
        and p["rx"][0]["profile"] == "c5-iq8-20m-179456"
        and len(schedule["boards"]) == 2
        and all(b["model"] == "C5" for b in schedule["boards"])
    )


def placements(cx, job, body):
    first = {r.role: r.location for r in body.plan.rx}
    visits = body.stations or [
        Visit(rx=[plans.Placement(role=r, location_id=loc) for r, loc in first.items()])
    ]
    require(
        not any(v.station_id for v in visits)
        and first == {p.role: p.location_id for p in visits[0].rx},
        422,
        "BAD_SITE",
        "新计划不能引用旧站次，首站位置必须与绑定的接收点一致",
    )
    plans.validate_visits(
        plans.location_ids(cx, job), visits, [r.model_dump() for r in body.plan.rx]
    )
    return visits


def compile_plan(cx, body):
    """Compute and hash the precise preview that will be frozen at publication."""
    job = plans.detail_job(cx, body.job_id)
    plan = body.plan
    require(
        job["kind"] == "iq" and job["scope"]["source"] == plan.source,
        409,
        "WRONG_KIND",
        "Job 类型或 IQ 来源不匹配",
    )
    require(
        job["version"] == body.job_version,
        409,
        "PLAN_CHANGED",
        "Job 已更新，请重新预览",
    )
    require(job["layout_locked"], 409, "CONFIRM_LAYOUT", "请先确认并锁定点位规划")
    check_source(plan)
    cap = plan.capture
    frequencies = plan.frequencies_hz or [plan.center_hz]
    require(
        frequencies[0] == plan.center_hz
        and cap.rounds % len(frequencies) == 0
        and (len(frequencies) == 1 or plan.source == "listen"),
        422,
        "IQ_FREQUENCIES",
        "仅监听允许轮间切频，列表应从中心频率开始且覆盖完整循环",
    )
    require(
        (cap.interval == "after_drain" and cap.interval_us == 0)
        or (cap.interval == "minimum" and cap.interval_us > 0),
        422,
        "IQ_INTERVAL",
        "回读和再武装耗时尚未验证，支持回读后继续或设置最小起点间隔",
    )
    boards, profiles = bindings(cx, plan, frequencies)
    visits = placements(cx, job, body)
    layout = layout_for(job)
    sites = {
        p[0]
        for p in cx.execute(
            "SELECT tx_site_id FROM visible_tx_site WHERE scene_version_id=? AND job_id IS ?",
            layout.params,
        )
    }
    # Conservative integer end for slot boundaries. Keep the actual sample
    # count in the profile for byte budgets and the full, untrimmed recording.
    window = min(
        p["sample_count"] * 1_000_000 // p["sample_rate_hz"] for p in profiles.values()
    )
    markers = timeline(plan, window, sites)
    check_reference_clock(plan, boards)
    per_round = 2 * sum(p["sample_count"] for p in profiles.values())
    total = per_round * cap.rounds * len(visits)
    require(
        cap.storage_limit_bytes is None or total <= cap.storage_limit_bytes,
        422,
        "IQ_STORAGE",
        "原始 IQ 数据超出存储上限",
        total_bytes=total,
    )
    name = body.name or ("IQ 监听" if plan.source == "listen" else "IQ 主动测量")
    config = plan.model_dump()
    if plan.sync.tx_origin is None:
        del config["sync"]["tx_origin"]
    if plan.source == "listen" and plan.silence is None:
        config["silence"] = "full_session"
    inputs = {
        "name": name,
        "job_id": body.job_id,
        "job_version": body.job_version,
        "tx_hash": layout_hash(cx, layout, "tx_site"),
        "rx_hash": layout_hash(cx, layout, "location"),
        "plan": config,
        "stations": [v.model_dump() for v in visits],
        "schedule": {
            "frequencies_hz": frequencies,
            "guard_us": GUARD_US if markers else 0,
            "markers": markers,
            "frame_us": {s.frame: FRAMES_US[s.frame] for s in plan.tx_slots},
            "profiles": profiles,
            "boards": boards,
            "common_window_us": window,
            "hardware_verified": False,
        },
    }
    if wireless_snapshot(inputs):
        notice = "单轮无线监听试验。核验、切换和回读会发送 CH11 管理帧，须在本机确认。"
    elif (
        plan.source == "listen"
        and plan.sync.method == "free"
        and plan.control_path == plan.data_path == "wired"
        and len(plan.rx) == len(frequencies) == 1
        and cap.interval == "after_drain"
    ):
        notice = "计划发布后需核验本机接收板、频点和静默范围，预览不会启动设备。"
    else:
        notice = "此组合仅可规划，实板时序与回读尚未验收。"
    preview = {
        **inputs["schedule"],
        "plan_hash": digest(encode(inputs)),
        "stations": len(visits),
        "rounds": cap.rounds,
        "total_rounds": cap.rounds * len(visits),
        "bytes_per_round": per_round,
        "total_bytes": total,
        "tx_slots": config["tx_slots"],
        "silence": config["silence"],
        "download_us": None,
        "blockers": [notice],
    }
    return preview, inputs, visits


@router.post("/plans/preview")
def preview_plan(request: Request, body: Experiment):
    with read(request) as (cx, _):
        return compile_plan(cx, body)[0]


@router.post("/plans/publish")
def publish_plan(request: Request, body: Experiment):
    def apply(cx, _):
        preview, inputs, visits = compile_plan(cx, body)
        require(
            body.plan_hash == preview["plan_hash"],
            409,
            "PLAN_CHANGED",
            "请重新预览 IQ 计划",
        )
        plans.editable(cx, plans.detail_job(cx, body.job_id)["scene_version_id"])
        config = inputs["plan"]
        combination = digest(encode([config, inputs["stations"]]))
        require(
            not one(
                cx,
                "SELECT 1 FROM task WHERE job_id=? AND combination=?",
                body.job_id,
                combination,
            ),
            409,
            "DUPLICATE_TASK",
            "相同 IQ 计划已创建，请检查已有任务和回收站",
        )
        key, stamp = uid(), now()
        cx.execute(
            """INSERT INTO task(task_id,job_id,kind,name,center_hz,radio,capture,quality_policy,
                    install,combination,created_at,updated_at)
               VALUES(?,?,'iq',?,?,?,?,'{}','{}',?,?,?)""",
            (
                key,
                body.job_id,
                inputs["name"],
                body.plan.center_hz,
                encode(config),
                encode(config["capture"]),
                combination,
                stamp,
                stamp,
            ),
        )
        cx.executemany(
            "INSERT INTO task_rx VALUES (?,?,?,'target',?,?)",
            [
                (key, rx.role, rx.device, rx.movement, body.plan.data_path)
                for rx in body.plan.rx
            ],
        )
        plan_id = plans.draft(
            cx,
            {"task_id": key, "active_plan_version_id": None},
            visits,
            "initial",
            {**inputs, "plan_hash": body.plan_hash},
        )["plan_version_id"]
        cx.execute(
            "UPDATE plan_version SET state='published',preview_hash=? WHERE plan_version_id=?",
            (body.plan_hash, plan_id),
        )
        cx.execute(
            "UPDATE task SET active_plan_version_id=? WHERE task_id=?", (plan_id, key)
        )
        cx.execute(
            "UPDATE job SET version=version+1,updated_at=? WHERE job_id=?",
            (stamp, body.job_id),
        )
        station_ids = [
            s[0]
            for s in cx.execute(
                "SELECT station_id FROM plan_station WHERE plan_version_id=? ORDER BY ordinal",
                (plan_id,),
            )
        ]
        return Change(
            "iq.plan.published",
            key,
            {
                **preview,
                "task_id": key,
                "plan_version_id": plan_id,
                "station_ids": station_ids,
                "version": 1,
                "job_version": body.job_version + 1,
                "url": f"/api/v1/tasks/{key}",
            },
            201,
        )

    return command(request, body, apply)
