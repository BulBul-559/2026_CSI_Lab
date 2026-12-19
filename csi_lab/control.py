"""Device assignment, one session per Hub and durable ordered command delivery."""

import json
import secrets

from fastapi import APIRouter, Request

from .http import Body, Change, Label, command, find, match, read, require
from .plans import detail_task, editable
from .radio import Capture, Devices, Option, normalize
from .recording import active_run, run_info
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter()
LEASE = 6000
WEB_LEASE = 16000


class Open(Body):
    task_id: Label | None = None
    task_version: int | None = None
    devices: Devices | None = None
    option: Option | None = None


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


def preset(cx, data, epoch):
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
        radio = task["radio"]
        target = task["capture"]["target_count"]
    else:
        require(data.devices and data.option, 422, "BAD_INPUT", "请指定设备与无线参数")
        radio = normalize(cx, data.devices, data.option, Capture(target_count=1))
        target = 1
    candidates = rows(
        cx,
        "SELECT * FROM node WHERE revoked_at IS NULL AND last_seen_at>?",
        now() - LEASE,
    )
    owners = {}
    for n in candidates:
        caps = json.loads(n["capabilities"] or "{}")
        if caps.get("hub_epoch") == epoch:
            for board in caps["devices"]:
                owners.setdefault((board["firmware_id"], board["path"]), []).append(
                    (n, board)
                )
    mapping = {}
    specs = [
        {"role": "tx", "device_id": radio["tx_device_id"], "path": radio["tx_path"]},
        *radio["rx"],
    ]
    for r in specs:
        role = r["role"]
        dev = find(cx, "device", r["device_id"])
        hits = owners.get((dev["firmware_id"], r["path"]), [])
        require(
            len(hits) == 1,
            409,
            "DEVICE_CONFLICT",
            "设备离线或有多个所属节点",
            device=dev["label"],
            path=r["path"],
        )
        n, b = hits[0]
        require(
            not dev["hardware_id"] or dev["hardware_id"] == b["hardware_id"],
            409,
            "DEVICE_CHANGED",
            "板卡身份已改变",
            role=role,
        )
        if r["path"] == "cache":
            require(
                (b.get("cache_capacity") or 0) >= target
                and n["node_id"] == mapping["tx"]["node_id"],
                409,
                "CACHE_UNAVAILABLE",
                "需由发射节点代收并核对缓存容量",
                role=role,
            )
        require(role not in mapping, 422, "BAD_ROLES", "接收角色不得占用 tx")
        mapping[role] = {
            **b,
            "device_id": dev["device_id"],
            "node_id": n["node_id"],
            "node_instance_id": n["node_instance_id"],
        }
    require(
        len({d["hardware_id"] for d in mapping.values()}) == len(mapping),
        409,
        "DEVICE_CONFLICT",
        "物理设备重复",
    )
    if radio["tx_path"] == "air":
        require(
            mapping["tx"]["node_id"] == mapping[radio["rx"][0]["role"]]["node_id"],
            409,
            "BAD_PATH",
            "无线控制需由第一路接收板桥接",
        )
    return {
        "config": radio,
        "devices": mapping,
        "config_hash": digest(encode([radio, mapping])),
        "target_count": target,
    }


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


def queue(cx, s, kind, run=None, stage="", ttl=15000):
    mapping = devices(cx, s)
    radio = json.loads(s["config"])
    view = run_info(cx, run["run_id"]) if run else None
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
        if view:
            payload.update(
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
        row["state"] != "queued"
        or not row["ttl_ms"]
        or row["hub_epoch"] != json.loads(n["capabilities"])["hub_epoch"]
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


@router.post("/sessions")
def start(request: Request, data: Open):
    def apply(cx, who):
        require(
            not current(cx) and not active_run(cx),
            409,
            "SESSION_BUSY",
            "请先停止当前会话",
        )
        hub = request.app.state.store.epoch
        profile = preset(cx, data, hub)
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
                now() + WEB_LEASE,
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
        queue(cx, find(cx, "session", key), "configure")
        return Change("session.configuring", key, detail(cx, key), 202)

    return command(request, data, apply)


@router.get("/sessions/{key}")
def info(request: Request, key: str):
    with read(request) as (cx, _):
        return detail(cx, key)


@router.post("/sessions/{key}/lease")
@router.post("/sessions/{key}/stop")
def update(request: Request, key: str, data: Lease):
    def apply(cx, who):
        s = find(cx, "session", key)
        require(
            s["generation"] == data.generation
            and s["state"] in ("ready", "configuring"),
            409,
            "SESSION_CHANGED",
            "会话已失效",
        )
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
