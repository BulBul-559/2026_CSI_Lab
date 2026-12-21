"""Joint queue snapshots, explicit one-visit consent and atomic human decisions."""

import json
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import checks, control, joint, joint_lock, packages, recording, route_plan
from .http import Body, Change, Label, command, find, match, read, require
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter()


class Save(Body):
    scope: route_plan.Scope
    preview_hash: Label


class Reorder(Body):
    visits: list[list[Label]] = Field(min_length=1)


class Token(Body):
    token: Label


class Start(Token):
    visit_id: Label
    fingerprint: Label
    accept_differences: bool = False
    arrival: recording.Arrival


class Review(packages.Decision):
    package_id: Label
    version: int


class Batch(Body):
    visit_id: Label
    token: Label | None = None
    selected: list[Review] = Field(min_length=1)


def summary(cx, key):
    q = joint.get(cx, key)
    return {
        **{
            k: q[k]
            for k in (
                "queue_id",
                "job_id",
                "version",
                "state",
                "active_visit",
                "updated_at",
                "fault",
                "lease_until",
                "stop_requested",
            )
        },
        "review": q["scope"]["review"],
        "order": q["scope"]["order"],
        **one(
            cx,
            """SELECT count(DISTINCT visit_id) visits,count(*) groups,
           count(*) FILTER(WHERE state='accepted') accepted,count(*) FILTER(WHERE state='review') pending
           FROM queue_line WHERE queue_id=?""",
            key,
        ),
    }


def detail(cx, key):
    q = joint.get(cx, key)
    result = summary(cx, key)
    visits = rows(
        cx,
        "SELECT visit_id,ordinal,setup FROM queue_visit WHERE queue_id=? ORDER BY ordinal",
        key,
    )
    before = q["scope"]["start_m"] or {}
    for v in visits:
        v["setup"] = json.loads(v["setup"])
        v["move"] = [
            p["role"]
            for p in v["setup"]["points"]
            if before.get(p["device_id"]) != p["xyz_m"]
        ]
        before = route_plan.coords(v)
        v["lines"] = []
    by_id = {v["visit_id"]: v for v in visits}
    for line in rows(
        cx,
        """SELECT l.*,a.attempt_id,a.session_id,a.run_id,a.stage,a.failure,r.state AS run_state,
        p.package_id,p.version AS package_version,p.status,p.matched,
        (SELECT count(*) FROM queue_attempt WHERE line_id=l.line_id) AS attempts
        FROM queue_line l LEFT JOIN queue_attempt a ON a.attempt_id=(
        SELECT max(attempt_id) FROM queue_attempt WHERE line_id=l.line_id)
        LEFT JOIN visible_run r ON r.run_id=a.run_id LEFT JOIN visible_package p ON p.run_id=a.run_id
        WHERE l.queue_id=? ORDER BY l.ordinal""",
        key,
    ):
        by_id[line["visit_id"]]["lines"].append(line)
    nxt = joint.next_visit(cx, key)
    return {
        **result,
        "job_name": find(cx, "job", q["job_id"])["name"],
        "visit_count": result["visits"],
        "visits": visits,
        "plans": q["plans"],
        "scope": q["scope"],
        "next_visit_id": nxt and nxt["visit_id"],
        "held": bool(q["owner"]),
    }


@router.post("/jobs/{job}/queues/preview")
def preview(request: Request, job: str, data: route_plan.Scope):
    with read(request) as (cx, _):
        result = route_plan.preview(cx, job, data)
        issues = {key: [] for key in result["plans"]}
        for key, leg in dict.fromkeys(
            (line["task_id"], line["leg"])
            for visit in result["visits"]
            for line in visit["lines"]
        ):
            t = result["plans"][key]
            outcome = checks.assess(
                cx,
                request.app.state.store,
                checks.Check(
                    kind="inspect",
                    task_id=key,
                    leg=leg,
                    task_version=t["version"],
                    target_count=t["capture"]["target_count"],
                    wiring_id=data.wiring_id,
                ),
            )
            issues[key] += [
                (leg + " · " if leg != "DL" else "") + i["reason"]
                for i in outcome["items"]
                if i["state"] in ("warning", "unknown", "fail")
            ]
        return {**result, "issues": issues}


@router.post("/jobs/{job}/queues")
def save(request: Request, job: str, data: Save):
    def apply(cx, who):
        result = route_plan.preview(cx, job, data.scope)
        require(
            result["preview_hash"] == data.preview_hash,
            409,
            "PREVIEW_CHANGED",
            "计划、布置或站次状态已变，请重新预览",
        )
        require(result["groups"], 409, "NO_VISITS", "没有符合条件的站次")
        return create(cx, who, job, result)

    return command(request, data, apply)


def create(cx, who, job, result):
    key = uid()
    cx.execute(
        """INSERT INTO queue(queue_id,job_id,operator_id,scope,preview_hash,plans,created_at,updated_at,state)
        VALUES(?,?,?,?,?,?,?,?,'planned')""",
        (
            key,
            job,
            who["operator_id"],
            encode(result["scope"]),
            result["preview_hash"],
            encode(result["plans"]),
            now(),
            now(),
        ),
    )
    for v in result["visits"]:
        vid = uid()
        cx.execute(
            "INSERT INTO queue_visit VALUES(?,?,?,?)",
            (vid, key, v["ordinal"], encode(v["setup"])),
        )
        cx.executemany(
            """INSERT INTO queue_line VALUES(?,?,?,?,?,?,?,?,?,?,'waiting',?)""",
            [
                (
                    uid(),
                    vid,
                    key,
                    i,
                    l["station_id"],
                    l["plan_version_id"],
                    l["task_id"],
                    l["station_no"],
                    l["original_version"],
                    l["baseline_package"],
                    l["leg"],
                )
                for i, l in enumerate(v["lines"], 1)
            ],
        )
    return Change("queue.created", key, summary(cx, key), 201)


@router.get("/jobs/{job}/queues")
def index(request: Request, job: str):
    with read(request) as (cx, _):
        return {
            "items": [
                summary(cx, r[0])
                for r in cx.execute(
                    "SELECT queue_id FROM visible_queue WHERE job_id=? ORDER BY updated_at DESC",
                    (job,),
                )
            ]
        }


@router.get("/queues/{key}")
def view(request: Request, key: str):
    with read(request) as (cx, _):
        return detail(cx, key)


@router.get("/queues/{key}/attempts")
def history(request: Request, key: str):
    with read(request) as (cx, _):
        find(cx, "queue", key)
        return {
            "items": rows(
                cx,
                """SELECT a.*,l.station_id,l.visit_id,p.package_id,t.trace_id FROM queue_line l
            JOIN queue_attempt a USING(line_id) LEFT JOIN visible_package p ON p.run_id=a.run_id
            LEFT JOIN run_trace t ON t.run_id=a.run_id WHERE queue_id=? ORDER BY attempt_id""",
                key,
            )
        }


@router.get("/queues/{key}/status")
def status(request: Request, key: str):
    with read(request) as (cx, _):
        q = one(
            cx,
            "SELECT version,state,lease_until,stop_requested FROM visible_queue WHERE queue_id=?",
            key,
        )
        require(q, 404, "NOT_FOUND", "该队列不存在")
        a = joint.active(cx)
        if a and a["queue_id"] == key:
            q["active_line"] = a["line_id"]
            q["paths"] = {
                role: {"path": d["path"], "port": d["port"]}
                for role, d in control.devices(cx, a).items()
            }
            if a["run_id"]:
                q["run"] = recording.run_info(cx, a["run_id"])
        return q


@router.post("/queues/{key}/reorder")
def reorder(request: Request, key: str, data: Reorder):
    def apply(cx, _):
        q = joint.get(cx, key)
        match(request, q)
        require(not q["owner"], 409, "QUEUE_BUSY", "请先暂停队列")
        old = detail(cx, key)["visits"]
        lookup = {l["line_id"]: v for v in old for l in v["lines"]}
        require(len(data.visits) == len(old), 409, "ORDER_CHANGED", "到访数量不符")
        cx.execute("UPDATE queue_visit SET ordinal=-ordinal WHERE queue_id=?", (key,))
        cx.execute("UPDATE queue_line SET ordinal=-ordinal WHERE queue_id=?", (key,))
        for i, ids in enumerate(data.visits, 1):
            require(ids and ids[0] in lookup, 409, "ORDER_CHANGED", "站点缺失或重复")
            v = lookup[ids[0]]
            require(
                set(ids) == {l["line_id"] for l in v["lines"]}
                and len(ids) == len(v["lines"]),
                409,
                "ORDER_CHANGED",
                "只能在同一到访内重排",
            )
            groups = {}
            offsets = {line_id: j for j, line_id in enumerate(ids)}
            for line in v["lines"]:
                groups.setdefault(line["station_id"], []).append(line["line_id"])
            for seq in groups.values():
                start = offsets[seq[0]]
                require(
                    ids[start : start + len(seq)] == seq,
                    409,
                    "ORDER_CHANGED",
                    "同一站次的上下行组必须按计划连续执行",
                )
            for j, l in enumerate(v["lines"]):
                if l["attempts"]:
                    require(
                        v["ordinal"] == i and ids[j] == l["line_id"],
                        409,
                        "LINE_LOCKED",
                        "已开始的站次不能移动",
                    )
            cx.execute(
                "UPDATE queue_visit SET ordinal=? WHERE visit_id=?", (i, v["visit_id"])
            )
            for j, n in enumerate(ids, 1):
                del lookup[n]
                cx.execute("UPDATE queue_line SET ordinal=? WHERE line_id=?", (j, n))
        joint.bump(cx, q, scope=encode({**q["scope"], "order": "custom"}))
        return Change("queue.reordered", key, summary(cx, key))

    return command(request, data, apply)


@router.get("/queues/{key}/inspect")
def inspect(request: Request, key: str):
    with read(request) as (cx, _):
        return joint.inspect(cx, request.app.state.store, joint.get(cx, key))


@router.post("/queues/{key}/start")
def start(request: Request, key: str, data: Start):
    store = request.app.state.store

    def apply(cx, who):
        q = joint.get(cx, key)
        match(request, q)
        joint_lock.guard(cx)
        require(
            not control.current(cx) and not recording.active_run(cx),
            409,
            "SESSION_BUSY",
            "请先释放当前设备会话",
        )
        check = joint.inspect(cx, store, q)
        require(
            check["can_start"]
            and check["fingerprint"] == data.fingerprint
            and data.visit_id == check["visit_id"],
            409,
            "CHECK_CHANGED",
            "接法、设备检查或到访已变化，请重新检查",
        )
        require(
            data.accept_differences
            or not any(l["differences"] for l in check["lines"]),
            409,
            "CONFIRM_PATH",
            "请确认与预设的接法差异",
        )
        roles = {
            p["role"] for p in json.loads(joint.next_visit(cx, key)["setup"])["points"]
        } - {"tx"}
        require(
            data.arrival.confirmed
            and len(data.arrival.rx) == len(roles)
            and {p.role for p in data.arrival.rx} == roles,
            422,
            "BAD_POSITION",
            "请确认本站各角色位置与方向",
        )
        for p in (data.arrival.tx, *data.arrival.rx):
            require(
                (p.source == "planned") == (p.xyz_m is None),
                422,
                "BAD_POSITION",
                "请核对计划与实测坐标",
            )
        joint.bump(
            cx,
            q,
            active_visit=data.visit_id,
            owner=digest(data.token),
            lease_until=now() + joint.LEASE_MS,
            confirmed_at=now(),
            arrival=data.arrival.model_dump_json(),
            state="running",
            fault=None,
            bindings=encode({l["line_id"]: l["fingerprint"] for l in check["lines"]}),
            actor=who["operator_id"],
            client_id=who["client_id"],
        )
        return Change("queue.started", key, summary(cx, key), 202)

    return command(request, data, apply)


def owns(q, who, token):
    require(
        q["owner"] == digest(token)
        and q["client_id"] == who["client_id"]
        and q["actor"] == who["operator_id"]
        and q["lease_until"] > now(),
        409,
        "LEASE_LOST",
        "执行权已变更，请重新核对本站进度",
    )


@router.post("/queues/{key}/lease")
@router.post("/queues/{key}/pause")
def renew(request: Request, key: str, data: Token):
    def apply(cx, who):
        q = joint.get(cx, key)
        owns(q, who, data.token)
        if request.url.path.endswith("/pause"):
            joint.bump(cx, q, stop_requested=1)
            return Change("queue.pausing", key, summary(cx, key))
        until = now() + joint.LEASE_MS
        cx.execute("UPDATE queue SET lease_until=? WHERE queue_id=?", (until, key))
        return Change(
            "queue.renewed", key, {"version": q["version"], "lease_until": until}
        )

    return command(request, data, apply)


@router.post("/queues/{key}/reviews")
def reviews(request: Request, key: str, data: Batch):
    ids = [r.package_id for r in data.selected]
    require(len(set(ids)) == len(ids), 422, "DUPLICATE", "一组只能审核一次")
    with read(request) as (cx, _):
        for r in data.selected:
            if r.decision == "accepted":
                packages.verify_package(cx, request.app.state.store, r.package_id)

    def apply(cx, who):
        q = joint.get(cx, key)
        match(request, q)
        if q["owner"]:
            owns(q, who, data.token or "")
        require(
            not q["owner"]
            or (
                q["active_visit"] == data.visit_id
                and not q["stop_requested"]
                and q["state"] == "review"
            ),
            409,
            "QUEUE_BUSY",
            "请等到本站进入人工复核",
        )
        require(
            q["scope"]["review"] == "visit" or len(ids) == 1,
            409,
            "EACH_REVIEW",
            "当前队列要求逐组审核",
        )
        current = rows(
            cx,
            """SELECT p.package_id,p.version FROM queue_line l JOIN queue_attempt a USING(line_id)
            JOIN visible_package p ON p.run_id=a.run_id WHERE l.queue_id=? AND l.visit_id=? AND l.state='review'
            AND a.ended_at IS NOT NULL AND p.status='pending_review'""",
            key,
            data.visit_id,
        )
        versions = {x["package_id"]: x["version"] for x in current}
        changed = [
            r.package_id
            for r in data.selected
            if versions.get(r.package_id) != r.version
        ]
        require(
            not changed,
            409,
            "REVIEW_CHANGED",
            "待审核记录已变更，本次未提交",
            changed=changed,
        )
        for r in data.selected:
            c = packages.decide(
                cx, who, r.package_id, r, packages.package_info(cx, r.package_id)
            )
            emit(cx, c.kind, r.package_id, c.body["version"])
            joint.reviewed(cx, r.package_id, r.decision)
        joint.after_review(cx, key)
        return Change("queue.reviewed", key, summary(cx, key))

    return command(request, data, apply)


class Discard(Body):
    confirmed: Literal[True]


@router.post("/queues/{key}/discard")
def discard(request: Request, key: str, data: Discard):
    def apply(cx, _):
        q = joint.get(cx, key)
        match(request, q)
        require(
            not q["owner"]
            and not one(
                cx, "SELECT 1 FROM queue_line WHERE queue_id=? AND state='review'", key
            ),
            409,
            "QUEUE_BUSY",
            "执行中或待审的队列不能移除",
        )
        cx.execute("DELETE FROM queue WHERE queue_id=?", (key,))
        return Change("queue.discarded", key, {"queue_id": key})

    return command(request, data, apply)
