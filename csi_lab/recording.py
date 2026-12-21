"""Station admission, trigger boundary and run history. Only the coordinator may release."""

import json
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field

from . import joint_lock, tracing
from .geometry import XYZ
from .http import Body, Change, Label, command, find, match, read, require
from .inventory import compatible
from .plans import detail_task, editable, station_info
from .radio import Capture, runtime_radio
from .store import emit, encode, now, one, rows, uid

router = APIRouter()
ACTIVE = "('settling','arming','recording','draining','finalizing')"


class Position(Body):
    source: Literal["planned", "measured"]
    xyz_m: XYZ | None = None
    orientation: dict[str, XYZ] | None = None
    error_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    note: str = ""


class Receiver(Position):
    role: Label


class Arrival(Body):
    confirmed: bool
    tx: Position
    rx: list[Receiver]


class Admission(Body):
    plan_version_id: Label
    session_id: Label
    generation: int
    arrival: Arrival
    capture: Capture
    previous_package_id: Label | None = None
    reason: Label


class Cancellation(Body):
    package_id: Label | None
    reason: Label
    token: Label | None = None


def active_run(cx):
    return one(cx, f"SELECT * FROM run WHERE state IN {ACTIVE}")


def pending(cx):
    return rows(
        cx,
        """SELECT p.package_id,p.run_id,p.version,q.queue_id
           FROM visible_package p
           LEFT JOIN queue_attempt a ON a.run_id=p.run_id
           LEFT JOIN queue_line l ON l.line_id=a.line_id
           LEFT JOIN visible_queue q ON q.queue_id=l.queue_id
           WHERE p.status='pending_review' ORDER BY p.package_id""",
    )


def run_info(cx, key):
    run = find(cx, "run", key)
    trace = one(cx, "SELECT trace_id FROM run_trace WHERE run_id=?", key)
    run["trace_id"] = trace and trace["trace_id"]
    run["arrival"] = json.loads(run["arrival"])
    run["remaining_ms"] = (
        max(0, run["created_at"] + run["settle_ms"] - now())
        if run["state"] == "settling"
        else 0
    )
    run["count_unit"] = "pair" if len(run["arrival"]["rx"]) > 1 else "packet"
    run["status_url"] = "/api/v1/runs/" + key
    package = one(
        cx, "SELECT package_id,status,matched FROM package WHERE run_id=?", key
    )
    run.update(package or {"package_id": None})
    run["items"] = rows(
        cx,
        """SELECT i.item_id,i.role,i.record_count,i.chunk_count,i.missing_reason,
        e.item_id IS NOT NULL AS end_received FROM item i LEFT JOIN item_end e USING(item_id)
        WHERE i.package_id=? ORDER BY i.role""",
        run["package_id"],
    )
    if trace and run["state"] in ("draining", "finalizing"):
        run["transfer"] = tracing.transfer_progress(cx, run)
    return run


def placement(actual, planned):
    result = actual.model_dump()
    require(
        (actual.source == "planned") == (actual.xyz_m is None),
        422,
        "BAD_POSITION",
        "实测位置需填写坐标，计划位置自动读取",
    )
    if actual.source == "planned":
        result["xyz_m"] = planned["xyz_m"]
    if not actual.orientation:
        result["orientation"] = planned.get("orientation") or planned.get(
            "default_orientation"
        )
    return {
        **result,
        "code": planned["code"],
        "reference": planned["reference"],
        "planned_xyz_m": planned["xyz_m"],
    }


def checked_station(cx, key, plan_id, session_id, generation, attempt_id=None):
    station = station_info(cx, key)
    require(
        station["plan_version_id"] == plan_id and not station["skip_reason"],
        409,
        "PLAN_CHANGED",
        "计划已更新或该站已跳过",
    )
    task = detail_task(cx, station["task_id"])
    editable(cx, find(cx, "job", task["job_id"])["scene_version_id"])
    session = find(cx, "session", session_id)
    actual = json.loads(session["config"])
    planned = runtime_radio(task["radio"], actual.get("leg", "DL"))
    if "leg" not in actual and task["radio"].get("direction", "DL") == "DL":
        actual.update(direction=actual.get("direction", "DL"), leg="DL")
    if session["lease_until"]:
        from .control import unavailable

        require(not unavailable(cx, session_id), 409, "NODE_LOST", "参与节点已失联")
    require(
        session["state"] == "ready"
        and session["generation"] == generation
        and task["task_id"] == session["task_id"]
        and compatible(planned, actual),
        409,
        "SESSION_CHANGED",
        "请核对当前会话、设备与任务",
    )
    joint_lock.allow(cx, session_id, key, plan_id, pending(cx), attempt_id)
    return station, task, session


def require_controller(record, client_id):
    require(
        record["client_id"] == client_id,
        409,
        "OTHER_TERMINAL",
        "其他终端正在控制采集，请在该组结束后接手",
    )


def check(cx, key, data, attempt_id=None, *, client_id=None):
    station, task, session = checked_station(
        cx, key, data.plan_version_id, data.session_id, data.generation, attempt_id
    )
    if client_id is not None:
        require_controller(session, client_id)
    current = active_run(cx)
    require(
        not current,
        409,
        "RUN_BUSY",
        "有录制请求正在执行",
        run_id=current and current["run_id"],
    )
    require(
        data.capture.model_dump() == task["capture"],
        422,
        "BAD_CAPTURE",
        "录制参数和计划不符",
    )
    prev = one(
        cx,
        "SELECT p.package_id FROM visible_package p JOIN run r USING(run_id) WHERE station_id=? ORDER BY p.package_id DESC LIMIT 1",
        key,
    )
    require(
        data.previous_package_id == (prev and prev["package_id"]),
        409,
        "HISTORY_CHANGED",
        "需要引用同站最新实录",
        latest=prev,
    )
    points = {p["role"]: p for p in station["rx"]}
    arrival = data.arrival
    require(
        arrival.confirmed
        and len(arrival.rx) == len(points)
        and {p.role for p in arrival.rx} == set(points),
        422,
        "BAD_POSITION",
        "请确认所有角色已到位",
    )
    tx = find(cx, "tx_site", task["tx_site_id"])
    tx["xyz_m"] = [tx[k] for k in "xyz"]
    tx["orientation"] = json.loads(tx["orientation"] or "null")
    positions = {
        "confirmed": True,
        "tx": {**placement(arrival.tx, tx), "tx_site_id": tx["tx_site_id"]},
        "rx": [
            {
                **placement(r, points[r.role]),
                "location_id": points[r.role]["location_id"],
            }
            for r in arrival.rx
        ],
    }
    config = json.loads(session["config"])
    by_role = {r["role"]: r for r in task["radio"]["rx"]}
    participants = {r["role"] for r in config["rx"]}
    positions["rx"] = [p for p in positions["rx"] if p["role"] in participants]
    bs = {**positions["tx"], "device_id": task["tx_device_id"], "scene_role": "BS"}
    ues = [
        {**p, "device_id": by_role[p["role"]]["device_id"], "scene_role": "UE"}
        for p in positions["rx"]
    ]
    up = config.get("direction", "DL") == "UL"
    positions.update(
        direction=config.get("direction", "DL"),
        leg=config.get("leg", "DL"),
        physical_tx=ues[0] if up else bs,
        physical_rx=[bs] if up else ues,
    )
    return {
        "version": station["version"],
        "arrival": positions,
        "config_hash": session["config_hash"],
        "capture": task["capture"],
    }


@router.post("/stations/{key}/preflight")
def preflight(request: Request, key: str, data: Admission):
    with read(request) as (cx, who):
        return check(cx, key, data, client_id=who["client_id"])


def create_run(cx, who, key, data, result):
    run = uid()
    stamp = now()
    cx.execute(
        """INSERT INTO run(run_id,session_id,plan_version_id,station_id,operator_id,client_id,state,arrival,
        settle_ms,target_count,previous_package_id,reason,created_at,updated_at,leg) VALUES (?,?,?,?,?,?,'settling',?,?,?,?,?,?,?,?)""",
        (
            run,
            data.session_id,
            data.plan_version_id,
            key,
            who["operator_id"],
            who["client_id"],
            encode(result["arrival"]),
            data.capture.settle_ms,
            data.capture.target_count,
            # Admission uses the visible history. Preserve the physical retake chain too.
            cx.execute(
                "SELECT max(package_id) FROM package JOIN run USING(run_id) WHERE station_id=?",
                (key,),
            ).fetchone()[0],
            data.reason,
            stamp,
            stamp,
            result["arrival"]["leg"],
        ),
    )
    cx.execute(
        "UPDATE station SET version=version+1,updated_at=? WHERE station_id=?",
        (stamp, key),
    )
    tracing.start(cx, run)
    return run


@router.post("/stations/{key}/runs")
def start(request: Request, key: str, data: Admission):
    def apply(cx, who):
        result = check(cx, key, data, client_id=who["client_id"])
        match(request, result)
        run = create_run(cx, who, key, data, result)
        return Change("run.created", run, run_info(cx, run), 202)

    return command(request, data, apply)


def progress(cx, key, expected, state, **values):
    row = find(cx, "run", key)
    require(row["state"] in expected, 409, "STATE_CHANGED", "录制阶段已改变")
    assert values.keys() <= {"frame_epoch", "failure", "intent"}
    fields = {
        **values,
        "state": state,
        "version": row["version"] + 1,
        "updated_at": now(),
    }
    cx.execute(
        "UPDATE run SET " + ",".join(k + "=?" for k in fields) + " WHERE run_id=?",
        (*fields.values(), key),
    )
    tracing.mark(cx, key, state)
    emit(cx, "run." + state, key, fields["version"])
    return find(cx, "run", key)


def release(cx, key, generation):
    """Caller has verified all prepared replies. Outbound listen commands share this transaction."""
    run = find(cx, "run", key)
    attempt = one(cx, "SELECT attempt_id FROM queue_attempt WHERE run_id=?", key)
    station, _task, _ = checked_station(
        cx,
        run["station_id"],
        run["plan_version_id"],
        run["session_id"],
        generation,
        attempt and attempt["attempt_id"],
    )
    require(run["frame_epoch"], 409, "BAD_EPOCH", "缺少正式发射标识")
    progress(cx, key, {"arming"}, "recording")
    pid = uid()
    stamp = now()
    cx.execute(
        "INSERT INTO package(package_id,run_id,previous_package_id,status,triggered_at) VALUES(?,?,?,'collecting',?)",
        (pid, key, run["previous_package_id"], stamp),
    )
    config = json.loads(find(cx, "session", run["session_id"])["config"])
    devices = {r["role"]: r["device_id"] for r in config["rx"]}
    arrival = json.loads(run["arrival"])
    for p in arrival["rx"]:
        if arrival.get("direction") == "UL":
            p = {**p, "receiver": arrival["physical_rx"][0]}
        cx.execute(
            "INSERT INTO item(item_id,package_id,device_id,role,location_id,placement) VALUES(?,?,?,?,?,?)",
            (uid(), pid, devices[p["role"]], p["role"], p["location_id"], encode(p)),
        )
    cx.execute(
        "UPDATE station SET first_triggered_at=coalesce(first_triggered_at,?),updated_at=?,version=version+1 WHERE station_id=?",
        (stamp, stamp, station["station_id"]),
    )
    emit(cx, "package.collecting", pid, 1)
    return run_info(cx, key)


@router.get("/runs/{key}/trace")
def trace(request: Request, key: str):
    with read(request) as (cx, _):
        return tracing.report(cx, key)


@router.get("/runs/{key}")
def detail(request: Request, key: str):
    with read(request) as (cx, _):
        return run_info(cx, key)


@router.get("/stations/{station_id}/history")
@router.get("/runs")
def history(
    request: Request,
    station_id: str | None = None,
    state: str | None = None,
    before: str | None = None,
    limit: int = Query(50, ge=1, le=50),
):
    with read(request) as (cx, _):
        data = rows(
            cx,
            """SELECT run_id FROM visible_run WHERE (? IS NULL OR station_id=?) AND (? IS NULL OR state=?)
            AND (? IS NULL OR run_id<?) ORDER BY run_id DESC LIMIT ?""",
            station_id,
            station_id,
            state,
            state,
            before,
            before,
            limit + 1,
        )
        return {
            "items": [run_info(cx, r["run_id"]) for r in data[:limit]],
            "next_cursor": data[limit - 1]["run_id"] if len(data) > limit else None,
        }


@router.post("/runs/{key}/cancel")
def cancel(request: Request, key: str, data: Cancellation):
    def apply(cx, who):
        from . import joint, queues

        run = run_info(cx, key)
        active = joint.active(cx)
        if active and active["run_id"] == key:
            queues.owns(joint.get(cx, active["queue_id"]), who, data.token or "")
        else:
            require_controller(run, who["client_id"])
        match(request, run)
        require(
            data.package_id == run["package_id"],
            412,
            "VERSION_CONFLICT",
            "放行状态已改变",
        )
        require(not run["intent"], 409, "STATE_CHANGED", "已请求结束")
        state = "draining" if data.package_id else "cancelled"
        if run["state"] == "arming":
            from .control import stop

            s = find(cx, "session", run["session_id"])
            if s["lease_until"]:
                stop(cx, s)
        progress(
            cx,
            key,
            {"settling", "arming", "recording", "draining"},
            state,
            intent="cancelled",
            failure=data.reason,
        )
        return Change("run.cancel_requested", key, run_info(cx, key), 202)

    return command(request, data, apply)
