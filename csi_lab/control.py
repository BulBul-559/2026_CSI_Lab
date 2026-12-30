"""Device assignment, one session per Hub and durable ordered command delivery."""

import json
import os
import secrets
import shutil
from typing import Literal

from fastapi import APIRouter, Request

from . import joint_lock, wiring
from .http import Body, Change, Label, command, find, match, read, require
from .inventory import LEASE, bind_paths, owners, stable_links
from .plans import detail_task, editable
from .radio import Capture, Devices, Option, legs, normalize, runtime_radio
from .recording import active_run, require_controller, run_info
from .store import digest, emit, encode, now, one, rows, uid
from .trial import TARGET

router = APIRouter()
WEB_LEASE = 16000


class Open(Body):
    leg: Label | None = None
    wiring_id: Label | None = None
    confirmed_path: Label | None = None
    task_id: Label | None = None
    task_version: int | None = None
    devices: Devices | None = None
    option: Option | None = None
    connection_paths: dict[str, Literal["usb", "cache", "ethernet", "air"]] | None = (
        None
    )


class OpenSession(Open):
    cache_probe: bool = False


class Lease(Body):
    generation: int


def current(cx):
    return one(
        cx, "SELECT * FROM session WHERE state IN ('ready','configuring','stopping')"
    )


def unavailable(cx, sid):
    return one(
        cx,
        """SELECT 1 FROM session_device d JOIN node n USING(node_id) WHERE session_id=?
     AND (n.node_instance_id IS NOT d.node_instance_id OR n.revoked_at IS NOT NULL OR n.last_seen_at IS NULL OR n.last_seen_at<=?)""",
        sid,
        now() - LEASE,
    )


def preset(cx, data, epoch, *, default_target=1):
    if data.task_id:
        require(
            not data.devices and not data.option,
            422,
            "BAD_INPUT",
            "任务和独立观测配置只能选一种",
        )
        task = detail_task(cx, data.task_id)
        editable(cx, find(cx, "job", task["job_id"])["scene_version_id"])
        require(
            task["version"] == data.task_version and task["active_plan_version_id"],
            409,
            "PLAN_CHANGED",
            "请先核对已发布计划与版本",
        )
        target = task["capture"]["target_count"]
        plan = task["radio"]
        groups = legs(plan)
        require(
            data.leg or len(groups) == 1,
            422,
            "LEG_REQUIRED",
            "请从采集队列选择本站收发组",
        )
        planned = runtime_radio(plan, data.leg or groups[0])
        requested = data.connection_paths or {}
    else:
        require(
            data.devices and data.option and not data.connection_paths,
            422,
            "BAD_INPUT",
            "请指定设备与无线参数",
        )
        planned = normalize(
            cx, data.devices, data.option, Capture(target_count=default_target)
        )
        requested = {
            role: path
            for role, path in {
                "tx": planned["tx_path"],
                **{r["role"]: r["path"] for r in planned["rx"]},
            }.items()
            if path != "auto"
        }
        target = default_target
    radio, mapping = bind_paths(cx, owners(cx, epoch), planned, requested, target)
    for role, b in mapping.items():
        info = b.get("info")
        if radio["channel"] in (1, 6) and radio["mode_id"] == 1:
            require(
                info,
                409,
                "UNSUPPORTED_PHY",
                f"{role} 需要支持 CH1、CH6 HT20 的新版固件和板端核验",
            )
        if info:
            require(
                ("5" if radio["channel"] == 157 else "2.4") in info["bands"]
                and radio["mode_id"] in info["modes"],
                409,
                "UNSUPPORTED_PHY",
                f"{role} 不支持目标频段或制式",
            )
            if b["path"] == "cache" and info["slots"] is not None:
                require(
                    info["slots"] >= target,
                    409,
                    "CACHE_UNAVAILABLE",
                    f"{role} 缓存容量不足，请降低目标或使用 USB",
                )
    return wiring.compare(
        cx,
        data,
        epoch,
        {
            "config": radio,
            "devices": mapping,
            "config_hash": digest(
                encode([radio, stable_links(list(mapping.values())), target])
            ),
            "target_count": target,
        },
    )


def devices(cx, s):
    return {
        d["role"]: json.loads(d["mapping"])
        for d in rows(
            cx, "SELECT * FROM session_device WHERE session_id=?", s["session_id"]
        )
    }


def detail(cx, key):
    s = find(cx, "session", key)
    s["config"] = json.loads(s["config"])
    s["devices"] = devices(cx, s)
    s["evidence"] = json.loads(s["evidence"] or "null")
    return s


def epoch(cx):
    while True:
        value = secrets.randbelow(4294967295) + 1
        if not one(
            cx,
            "SELECT 1 FROM run WHERE frame_epoch=? UNION ALL SELECT 1 FROM session WHERE frame_epoch=?",
            value,
            value,
        ):
            return value


def queue(cx, s, kind, run=None, stage="", ttl=15000, required_slots=None):
    mapping = devices(cx, s)
    radio = json.loads(s["config"])
    view = run_info(cx, run["run_id"]) if run else None
    item = joint_lock.association(cx, s["session_id"])
    check_count = (
        detail_task(cx, s["task_id"])["capture"]["target_count"]
        if kind == "configure" and s["task_id"]
        else None
    )
    for node in {d["node_id"] for d in mapping.values()}:
        mine = {r: d for r, d in mapping.items() if d["node_id"] == node}
        if stage == "listen" and not set(mine) - {"tx"}:
            continue
        if stage == "transmit" and "tx" not in mine:
            continue
        instance = next(iter(mine.values()))["node_instance_id"]
        no = one(
            cx,
            "SELECT coalesce(max(command_no),0)+1 n FROM node_command WHERE node_id=? AND node_instance_id=?",
            node,
            instance,
        )["n"]
        payload = {
            "config": radio,
            "devices": mapping,
            "assigned_roles": sorted(mine),
            "config_hash": s["config_hash"],
            "frame_epoch": view["frame_epoch"] if view else s["frame_epoch"],
            "generation": s["generation"],
        }
        if item:
            payload["queue_line_id"] = item["line_id"]
        if kind.startswith("trial_"):
            payload.update(
                target_count=TARGET,
                required_slots=max(TARGET, required_slots or 0),
                assigned_items={r: None for r in mine if r != "tx"},
            )
        if check_count is not None:
            payload["target_count"] = check_count
        if view:
            payload.update(
                trace_id=view["trace_id"],
                package_id=view["package_id"],
                target_count=view["target_count"],
                assigned_items={
                    i["role"]: i["item_id"] for i in view["items"] if i["role"] in mine
                },
            )
        cx.execute(
            """INSERT INTO node_command(command_id,command_no,node_id,node_instance_id,hub_epoch,session_id,run_id,type,stage,payload,deadline,state,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'queued',?)""",
            (
                uid(),
                no,
                node,
                instance,
                s["hub_epoch"],
                s["session_id"],
                view and view["run_id"],
                kind,
                stage,
                encode(payload),
                now() + ttl,
                now(),
            ),
        )


def void(cx, s):
    cx.execute(
        "UPDATE node_command SET state='void' WHERE session_id=? AND state='queued'",
        (s["session_id"],),
    )


def inbox(cx, n, last):
    row = one(
        cx,
        """SELECT * FROM node_command WHERE node_id=? AND node_instance_id=? AND
        (state='queued' OR command_no>?) ORDER BY command_no LIMIT 1""",
        n["node_id"],
        n["node_instance_id"],
        last,
    )
    # A heartbeat may race the ACK response. Wait for the node cursor to
    # advance instead of reissuing the acknowledged command as a cancellation.
    if not row or row["state"] == "ack":
        return []
    row["ttl_ms"] = max(0, row["deadline"] - now())
    payload = json.loads(row.pop("payload"))
    row["generation"] = payload["generation"]
    row["frame_epoch"] = payload["frame_epoch"]
    if (
        (
            row["state"] != "queued"
            or not row["ttl_ms"]
            or row["hub_epoch"] != json.loads(n["capabilities"])["hub_epoch"]
        )
        or row["type"] == "trial_tx"
        and unavailable(cx, row["session_id"])
    ):
        row["type"] = "void"
        payload = {}
    elif row["run_id"] and row["type"] in ("trigger", "prepare"):
        run = find(cx, "run", row["run_id"])
        if (
            run["state"] not in ("arming", "recording")
            or run["intent"]
            or unavailable(cx, row["session_id"])
        ):
            row["type"] = "void"
            payload = {}
    row["payload"] = payload
    row.pop("result")
    return [row]


def stop(cx, s):
    void(cx, s)
    queue(cx, s, "stop", ttl=6000)
    cx.execute(
        "UPDATE session SET state='stopping',version=version+1 WHERE session_id=?",
        (s["session_id"],),
    )
    emit(cx, "session.stopping", s["session_id"], s["version"] + 1)


@router.post("/sessions/preflight")
def preflight(request: Request, data: Open):
    with read(request) as (cx, _):
        return preset(cx, data, request.app.state.store.epoch)


def storage_status(store, profile):
    try:
        free = shutil.disk_usage(store.root).free
        floor = (
            profile["target_count"] * len(profile["config"]["rx"]) * 1024 + 1024 * 1024
        )
        writable = all(
            os.access(store.root / name, os.W_OK) for name in ("objects", "staging")
        )
    except OSError:
        return False, "无法核对存储空间"
    if not writable or free < floor:
        return False, "请检查写入权限与剩余空间"
    return True, f"可用 {free // 1048576} MiB"


def reserve(cx, who, hub, data, profile, *, trial=False, queue_id=None):
    joint_lock.guard(cx, queue_id)
    require(
        not one(cx, "SELECT 1 FROM mode_operation WHERE state IN ('queued','switching')"),
        409,
        "MODE_BUSY",
        "设备应用切换中，请等待重新核验",
    )
    require(
        not one(cx, "SELECT 1 FROM iq_run WHERE state IN ('queued','recording','stopping')"),
        409, "SESSION_BUSY", "IQ 采集尚未清场",
    )
    require(
        not one(cx, "SELECT 1 FROM iq_observation WHERE state IN ('queued','observing','stopping')"),
        409, "SESSION_BUSY", "IQ 观测尚未释放设备",
    )
    require(
        not current(cx) and not active_run(cx), 409, "SESSION_BUSY", "请先停止当前会话"
    )
    require(
        not one(cx, "SELECT 1 FROM device_check WHERE state='recovering'"),
        409,
        "RECOVERING",
        "上次试发尚未确认清场，请在设备管理查看恢复状态",
    )
    for role, board in profile["devices"].items():
        require(
            board["info"]["idle"],
            409,
            "DEVICE_BUSY",
            f"{role} 板端仍有操作，请等待空闲后重新检查",
        )
    wiring.confirm(cx, who, profile, data, trial=trial)
    key = uid()
    generation = one(cx, "SELECT coalesce(max(generation),0)+1 n FROM session")["n"]
    cx.execute(
        """INSERT INTO session(session_id,task_id,client_id,state,hub_epoch,generation,frame_epoch,config,config_hash,created_at,lease_until)
     VALUES(?,?,?,'configuring',?,?,?,?,?,?,?)""",
        (
            key,
            data.task_id,
            who["client_id"],
            hub,
            generation,
            epoch(cx),
            encode(profile["config"]),
            profile["config_hash"],
            now(),
            now() + (60000 if trial else WEB_LEASE),
        ),
    )
    for role, d in profile["devices"].items():
        cx.execute(
            "INSERT INTO session_device VALUES(?,?,?,?,?,?,?)",
            (
                key,
                d["device_id"],
                role,
                d["node_id"],
                d["node_instance_id"],
                d["path"],
                encode(d),
            ),
        )
    return key


@router.post("/sessions")
def start(request: Request, data: OpenSession):
    def apply(cx, who):
        require(
            not current(cx) and not active_run(cx),
            409,
            "SESSION_BUSY",
            "请先停止当前会话",
        )
        store = request.app.state.store
        profile = preset(cx, data, store.epoch)
        rx = profile["config"]["rx"]
        if data.cache_probe:
            require(
                not data.task_id and len(rx) == 1 and rx[0]["path"] == "cache",
                409,
                "BAD_PATH",
                "缓存核验只允许单块无线缓存接收板，不能同时绑定任务",
            )
        else:
            require(
                data.task_id or all(r["path"] == "usb" for r in rx),
                409,
                "BAD_PATH",
                "独立观测需要 USB 接收板。无线缓存请使用任务录制或试发自检",
            )
        ready, reason = storage_status(store, profile)
        require(ready, 409, "STORAGE_UNAVAILABLE", reason)
        key = reserve(cx, who, store.epoch, data, profile)
        queue(cx, find(cx, "session", key), "configure")
        return Change("session.configuring", key, detail(cx, key), 202)

    return command(request, data, apply)


@router.get("/sessions/{key}")
def info(request: Request, key: str):
    with read(request) as (cx, _):
        return detail(cx, key)


@router.post("/sessions/{key}/lease")
@router.post("/sessions/{key}/stop")
@router.post("/sessions/{key}/claim")
def update(request: Request, key: str, data: Lease):
    def apply(cx, who):
        s = find(cx, "session", key)
        require(
            not joint_lock.association(cx, key),
            409,
            "QUEUE_BUSY",
            "联合采集会话由队列统一管理",
        )
        require(
            not one(cx, "SELECT 1 FROM device_check WHERE session_id=?", key),
            409,
            "TRIAL_ACTIVE",
            "试发由自检流程统一释放",
        )
        require(
            s["generation"] == data.generation
            and s["state"] in ("ready", "configuring"),
            409,
            "SESSION_CHANGED",
            "会话已失效",
        )
        if request.url.path.endswith("/claim"):
            match(request, s)
            require(not active_run(cx), 409, "RUN_BUSY", "请等当前录制结束后再接手")
            require(not unavailable(cx, key), 409, "NODE_LOST", "参与节点已失联")
            require(
                s["task_id"]
                and s["state"] == "ready"
                and (s["lease_until"] or 0) > now(),
                409,
                "SESSION_CHANGED",
                "仅可接手仍在有效期内的就绪任务会话",
            )
            require(
                s["client_id"] != who["client_id"], 409, "ALREADY_HELD", "本机已在控制"
            )
            # Only the browser owner changes. No commands or new RF session.
            cx.execute(
                "UPDATE session SET client_id=?,version=version+1,lease_until=? WHERE session_id=?",
                (who["client_id"], now() + WEB_LEASE, key),
            )
            return Change("session.claimed", key, detail(cx, key))
        if s["task_id"]:
            require_controller(s, who["client_id"])
        if request.url.path.endswith("/stop"):
            match(request, s)
            require(not active_run(cx), 409, "RUN_BUSY", "请先完成或明确取消当前录制")
            stop(cx, s)
            return Change("session.stop_requested", key, detail(cx, key), 202)
        cx.execute(
            "UPDATE session SET lease_until=? WHERE session_id=?",
            (now() + WEB_LEASE, key),
        )
        return Change(
            "session.lease",
            key,
            {"generation": s["generation"], "remaining_ms": WEB_LEASE},
        )

    return command(request, data, apply)
