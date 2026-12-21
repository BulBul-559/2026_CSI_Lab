"""Versioned site plans. A visit binds all receiver placements atomically."""

import csv
import io
import json
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from . import maps
from .geometry import XYZ
from .http import Body, Change, Label, Problem, command, find, match, read, require
from .layouts import layout_for, layout_hash
from .radio import Capture, Devices, Option, normalize
from .scenes import active
from .store import digest, encode, now, one, rows, uid

router = APIRouter()
router.include_router(maps.router)


class Job(Body):
    name: Label
    tx_site_ids: list[Label] = Field(min_length=1)
    radio_options: list[Option] = Field(min_length=1)
    device_sets: list[Devices] = Field(min_length=1)
    required_combinations: list[Label] = Field(default_factory=list)
    exceptions: dict[str, Label] = Field(default_factory=dict)


class Placement(Body):
    role: Label
    location_id: Label
    orientation: dict[str, XYZ] | None = None
    note: str = ""


class Visit(Body):
    station_id: Label | None = None
    rx: list[Placement] = Field(min_length=1, max_length=2)
    required: bool = True
    instruction: str = ""


Visits = Annotated[list[Visit], Field(min_length=1, max_length=10000)]


class Expand(Body):
    combinations: list[Label]
    stations: Visits
    capture: Capture = Field(default_factory=Capture)
    quality_policy: dict = Field(default_factory=dict)
    install: dict = Field(default_factory=dict)
    plan_input: dict = Field(default_factory=dict)
    preview_hash: str | None = None


class Revision(Body):
    stations: Visits
    plan_input: dict = Field(default_factory=dict)
    reason: Label
    base_plan_version_id: str | None


class Publish(Body):
    plan_version_id: Label
    base_plan_version_id: str | None
    preview_hash: Label


class Skip(Body):
    plan_version_id: Label
    reason: Label


def editable(cx, scene_id):
    scene = find(cx, "scene_version", scene_id)
    active(cx, scene["project_id"])


def decode(row, *fields):
    for name in fields:
        row[name] = json.loads(row[name])
    return row


def detail_job(cx, key):
    return decode(find(cx, "job", key), "scope")


def detail_task(cx, key):
    return decode(
        find(cx, "task", key), "radio", "capture", "quality_policy", "install"
    )


def combinations(job):
    for i, tx in enumerate(job.tx_site_ids):
        for j, opt in enumerate(job.radio_options):
            for k, devices in enumerate(job.device_sets):
                yield f"{i}.{j}.{k}", tx, opt, devices


def validate_job(cx, scene_id, owner, data):
    sites = {
        r[0]
        for r in cx.execute(
            "SELECT tx_site_id FROM tx_site WHERE scene_version_id=? AND job_id IS ?",
            (scene_id, owner),
        )
    }
    require(
        set(data.tx_site_ids) <= sites
        and len(set(data.tx_site_ids)) == len(data.tx_site_ids),
        422,
        "BAD_TX",
        "Tx 位置重复或不在当前布局",
    )
    codes = {c for c, *_ in combinations(data)}
    require(
        set(data.required_combinations) <= codes and data.exceptions.keys() <= codes,
        422,
        "BAD_MATRIX",
        "必采或例外组合不存在",
    )


@router.post("/scenes/{scene_id}/jobs")
def new_job(request: Request, scene_id: str, data: Job):
    """Compatibility endpoint for clients planning points before creating a Job."""

    def apply(cx, _):
        editable(cx, scene_id)
        validate_job(cx, scene_id, None, data)
        key = uid()
        cx.execute(
            "INSERT INTO job(job_id,scene_version_id,name,scope,created_at,updated_at,layout_locked) VALUES(?,?,?,?,?,?,1)",
            (key, scene_id, data.name, encode(data.model_dump()), now(), now()),
        )
        return Change(
            "job.created",
            key,
            {**detail_job(cx, key), "url": f"/api/v1/jobs/{key}"},
            201,
        )

    return command(request, data, apply)


@router.put("/jobs/{key}")
def configure_job(request: Request, key: str, data: Job):
    def apply(cx, _):
        job = detail_job(cx, key)
        match(request, job)
        editable(cx, job["scene_version_id"])
        require(job["layout_locked"], 409, "CONFIRM_LAYOUT", "请先确认并锁定点位规划")
        require(
            not one(cx, "SELECT 1 FROM task WHERE job_id=?", key),
            409,
            "IN_USE",
            "已有任务，请新建 Job 并复制点位",
        )
        validate_job(cx, *layout_for(job).params, data)
        cx.execute(
            "UPDATE job SET name=?,scope=?,version=version+1,updated_at=? WHERE job_id=?",
            (data.name, encode(data.model_dump()), now(), key),
        )
        return Change("job.configured", key, detail_job(cx, key))

    return command(request, data, apply)


class ExtraTx(Body):
    tx_site_ids: list[Label] = Field(min_length=1)


@router.post("/jobs/{key}/extend-tx")
def extend_tx(request: Request, key: str, data: ExtraTx):
    def apply(cx, _):
        job = detail_job(cx, key)
        match(request, job)
        editable(cx, job["scene_version_id"])
        require(
            job["layout_locked"] and job["scope"]["tx_site_ids"],
            409,
            "CONFIRM_LAYOUT",
            "请先确认点位并配置设备",
        )
        # Existing combination indices, including exceptions, never shift.
        spec = Job.model_validate(job["scope"])
        spec.tx_site_ids.extend(data.tx_site_ids)
        validate_job(cx, *layout_for(job).params, spec)
        cx.execute(
            "UPDATE job SET scope=?,version=version+1,updated_at=? WHERE job_id=?",
            (encode(spec.model_dump()), now(), key),
        )
        return Change("job.extended", key, detail_job(cx, key))

    return command(request, data, apply)


@router.get("/scenes/{scene_id}/jobs")
def jobs(request: Request, scene_id: str):
    with read(request) as (cx, _):
        return {
            "items": [
                decode(r, "scope")
                for r in rows(
                    cx,
                    "SELECT * FROM job WHERE scene_version_id=? ORDER BY job_id",
                    scene_id,
                )
            ]
        }


@router.get("/jobs/{key}")
def job_info(request: Request, key: str):
    with read(request) as (cx, _):
        return detail_job(cx, key)


def validate_visits(scene_locations, visits, rx):
    roles = {r["role"] for r in rx}
    fixed = {r["role"] for r in rx if r["movement"] == "fixed"}
    first = {}
    for i, v in enumerate(visits, 1):
        require(
            len(v.rx) == len(roles) and {p.role for p in v.rx} == roles,
            422,
            "BAD_ROLES",
            "每一站都必须指定所有接收角色",
            row=i,
        )
        for p in v.rx:
            require(
                p.location_id in scene_locations,
                422,
                "BAD_SITE",
                "接收点不在当前场景",
                row=i,
                role=p.role,
            )
            if p.role in fixed:
                require(
                    first.setdefault(p.role, p.location_id) == p.location_id,
                    422,
                    "FIXED_MOVED",
                    "固定角色位置发生变化",
                    row=i,
                    role=p.role,
                )


def location_ids(cx, job):
    return {
        r[0]
        for r in cx.execute(
            "SELECT location_id FROM location WHERE scene_version_id=? AND job_id IS ?",
            layout_for(job).params,
        )
    }


def expansion(cx, job, data):
    require(job["layout_locked"], 409, "CONFIRM_LAYOUT", "请先确认并锁定点位规划")
    require(
        job["scope"]["tx_site_ids"],
        409,
        "JOB_NOT_CONFIGURED",
        "请先配置 Job 的发射位置和设备",
    )
    spec = Job.model_validate(job["scope"])
    ids = location_ids(cx, job)
    require(
        not any(s.station_id for s in data.stations),
        422,
        "BAD_SITE",
        "初始布置不接受旧站次 ID",
    )
    selected = set(data.combinations)
    required = set(spec.required_combinations) - spec.exceptions.keys()
    existing = {
        r[0]
        for r in cx.execute(
            "SELECT combination FROM task WHERE job_id=?", (job["job_id"],)
        )
    }
    matrix = []
    checked = {}
    for code, tx, opt, devices in combinations(spec):
        row = {
            "combination": code,
            "tx_site_id": tx,
            "selected": code in selected,
            "required": code in required,
            "created": code in existing,
            "error": None,
        }
        try:
            config = normalize(cx, devices, opt, data.capture)
            roles = encode(config["rx"])
            if roles not in checked:
                validate_visits(ids, data.stations, config["rx"])
                checked[roles] = True
            row["radio"] = config
        except Problem as exc:
            row["error"] = exc.error
        matrix.append(row)
    require(
        len(selected) == len(data.combinations)
        and selected <= {r["combination"] for r in matrix},
        422,
        "BAD_MATRIX",
        "组合未知或重复",
    )
    valid = [r for r in matrix if r["selected"] and not r["error"] and not r["created"]]
    n = len(data.stations)
    total = n * len(valid)
    preview_hash = digest(
        encode(
            [
                job["job_id"],
                job["version"],
                layout_hash(cx, layout_for(job), "location"),
                layout_hash(cx, layout_for(job), "tx_site"),
                data.model_dump(exclude={"preview_hash"}),
                matrix,
            ]
        )
    )
    return {
        "matrix": matrix,
        "tasks": len(valid),
        "stations": total,
        "packages": total,
        "items": n * sum(len(r["radio"]["rx"]) for r in valid),
        "events": total * data.capture.target_count,
        "tx_us": n
        * data.capture.target_count
        * sum(r["radio"]["period_us"] for r in valid),
        "settle_ms": total * data.capture.settle_ms,
        "unestimated": ["movement", "upload"],
        "missing_required": sorted(required - selected - existing),
        "preview_hash": preview_hash,
    }


@router.post("/jobs/{job_id}/task-preview")
def task_preview(request: Request, job_id: str, data: Expand):
    with read(request) as (cx, _):
        return expansion(cx, detail_job(cx, job_id), data)


def draft(cx, task, visits, reason, inputs):
    task_id = task["task_id"]
    key = uid()
    base = task["active_plan_version_id"]
    prior = {}
    locked = set()
    if base:
        for row in station_rows(cx, base):
            prior[row["station_id"]] = row
            if row["first_triggered_at"] is not None:
                locked.add(row["station_id"])
    seen = set()
    new = []
    bindings = []
    placements = []
    stamp = now()
    for i, v in enumerate(visits, 1):
        sid = v.station_id or uid()
        if v.station_id:
            require(
                sid in prior and sid not in seen,
                422,
                "BAD_SITE",
                "站次重复或不属于原计划",
                row=i,
            )
            if sid in locked:
                old = prior[sid]
                require(
                    {p.role: p.model_dump() for p in v.rx}
                    == {
                        p["role"]: {k: p[k] for k in Placement.model_fields}
                        for p in old["rx"]
                    }
                    and old["required"] == v.required,
                    409,
                    "STATION_LOCKED",
                    "已执行的站次不得更改布置",
                )
        else:
            new.append((sid, task_id, stamp, stamp))
        seen.add(sid)
        bindings.append((key, sid, i, v.required, v.instruction))
        for p in v.rx:
            placements.append(
                (
                    key,
                    sid,
                    p.role,
                    p.location_id,
                    encode(p.orientation) if p.orientation else None,
                    p.note,
                )
            )
    require(locked <= seen, 409, "STATION_LOCKED", "不能移除已触发的站次")
    rev = one(
        cx,
        "SELECT coalesce(max(revision_no),0)+1 n FROM plan_version WHERE task_id=?",
        task_id,
    )["n"]
    h = digest(encode([base, bindings, placements, inputs]))
    cx.execute(
        "INSERT INTO plan_version VALUES(?,?,?,'draft',?,?,?,?,?)",
        (key, task_id, rev, base, reason, encode(inputs), h, stamp),
    )
    cx.executemany(
        "INSERT INTO station(station_id,task_id,created_at,updated_at) VALUES(?,?,?,?)",
        new,
    )
    cx.executemany("INSERT INTO plan_station VALUES(?,?,?,?,?)", bindings)
    cx.executemany("INSERT INTO station_rx VALUES(?,?,?,?,?,?)", placements)
    return {
        "plan_version_id": key,
        "base_plan_version_id": base,
        "preview_hash": h,
        "revision_no": rev,
    }


def insert_receivers(cx, key, r):
    cx.executemany(
        "INSERT INTO task_rx VALUES (?,?,?,?,?,?)",
        [
            (
                key,
                p["role"],
                p["device_id"],
                p["purpose"],
                p["movement"],
                p["path"],
            )
            for p in r["rx"]
        ],
    )


@router.post("/jobs/{job_id}/tasks")
def expand(request: Request, job_id: str, data: Expand):
    def apply(cx, _):
        job = detail_job(cx, job_id)
        editable(cx, job["scene_version_id"])
        match(request, job)
        result = expansion(cx, job, data)
        require(
            result["preview_hash"] == data.preview_hash,
            409,
            "SELECTION_CHANGED",
            "请重新预览",
        )
        require(
            data.combinations
            and result["tasks"] == len(data.combinations)
            and not result["missing_required"],
            422,
            "BAD_MATRIX",
            "组合不可用、已创建或有未选的必采项",
        )
        tasks = []
        for row in result["matrix"]:
            if not row["selected"]:
                continue
            key = uid()
            r = row["radio"]
            cx.execute(
                """INSERT INTO task(task_id,job_id,tx_site_id,tx_device_id,channel,mode_id,center_hz,radio,
                capture,quality_policy,install,combination,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    job_id,
                    row["tx_site_id"],
                    r["tx_device_id"],
                    r["channel"],
                    r["mode_id"],
                    r["center_hz"],
                    encode(r),
                    encode(data.capture.model_dump()),
                    encode(data.quality_policy),
                    encode(data.install),
                    row["combination"],
                    now(),
                    now(),
                ),
            )
            insert_receivers(cx, key, r)
            plan = draft(
                cx, detail_task(cx, key), data.stations, "initial", data.plan_input
            )
            tasks.append({"task_id": key, "version": 1, **plan})
        cx.execute(
            "UPDATE job SET version=version+1,updated_at=? WHERE job_id=?",
            (now(), job_id),
        )
        return Change(
            "job.expanded",
            job_id,
            {"items": tasks, "version": job["version"] + 1, "url": request.url.path},
            201,
        )

    return command(request, data, apply)


@router.get("/jobs/{job_id}/tasks")
def tasks(request: Request, job_id: str):
    with read(request) as (cx, _):
        return {
            "items": [
                decode(r, "radio", "capture", "quality_policy", "install")
                for r in rows(
                    cx, "SELECT * FROM task WHERE job_id=? ORDER BY task_id", job_id
                )
            ]
        }


@router.get("/tasks/{task_id}")
def task_info(request: Request, task_id: str):
    with read(request) as (cx, _):
        return detail_task(cx, task_id)


class TaskSettings(Body):
    tx_site_id: Label
    capture: Capture
    signal: Option
    devices: Devices


@router.put("/tasks/{task_id}/settings")
def task_settings(request: Request, task_id: str, data: TaskSettings):
    """A change to radio settings must never relabel historical measurements."""

    def apply(cx, _):
        task = detail_task(cx, task_id)
        for_change(request, cx, task_id, task["active_plan_version_id"])
        require(
            not one(
                cx,
                "SELECT 1 FROM run JOIN station USING(station_id) WHERE station.task_id=?",
                task_id,
            ),
            409,
            "HAS_RUNS",
            "已有录制历史，请新增任务，以免改变历史数据的含义",
        )
        job = detail_job(cx, task["job_id"])
        spec = Job.model_validate(job["scope"])
        radio = normalize(cx, data.devices, data.signal, data.capture)
        old = {r["role"]: r["movement"] for r in task["radio"]["rx"]}
        require(
            old == {r.role: r.movement for r in data.devices.rx},
            409,
            "BAD_ROLES",
            "接收角色或移动方式变化时请重新规划站次",
        )

        # Reuse an existing matrix entry or append it. Never mutate a shared entry in place.
        def slot(seq, value):
            if value not in seq:
                seq.append(value)
            return seq.index(value)

        code = ".".join(
            map(
                str,
                [
                    slot(spec.tx_site_ids, data.tx_site_id),
                    slot(spec.radio_options, data.signal),
                    slot(spec.device_sets, data.devices),
                ],
            )
        )
        validate_job(cx, *layout_for(job).params, spec)
        require(
            not one(
                cx,
                "SELECT 1 FROM task WHERE job_id=? AND combination=? AND task_id<>?",
                job["job_id"],
                code,
                task_id,
            ),
            409,
            "DUPLICATE_TASK",
            "该发射点、信号与设备组合已有任务",
        )
        require(
            code == task["combination"]
            or task["combination"] not in spec.required_combinations,
            409,
            "REQUIRED",
            "不可替换必采组合，请另建任务",
        )
        cx.execute(
            "UPDATE job SET scope=?,version=version+1,updated_at=? WHERE job_id=?",
            (encode(spec.model_dump()), now(), job["job_id"]),
        )
        cx.execute(
            """UPDATE task SET tx_site_id=?,tx_device_id=?,channel=?,mode_id=?,center_hz=?,radio=?,
                   capture=?,combination=?,version=version+1,updated_at=? WHERE task_id=?""",
            (
                data.tx_site_id,
                radio["tx_device_id"],
                radio["channel"],
                radio["mode_id"],
                radio["center_hz"],
                encode(radio),
                encode(data.capture.model_dump()),
                code,
                now(),
                task_id,
            ),
        )
        cx.execute("DELETE FROM task_rx WHERE task_id=?", (task_id,))
        insert_receivers(cx, task_id, radio)
        return Change("task.settings", task_id, detail_task(cx, task_id))

    return command(request, data, apply)


@router.get("/tasks/{task_id}/plans")
def plans(request: Request, task_id: str):
    with read(request) as (cx, _):
        return {
            "items": [
                decode(r, "inputs")
                for r in rows(
                    cx,
                    "SELECT * FROM plan_version WHERE task_id=? ORDER BY revision_no DESC",
                    task_id,
                )
            ]
        }


def for_change(request, cx, task_id, base):
    task = detail_task(cx, task_id)
    match(request, task)
    require(
        not one(
            cx,
            "SELECT 1 FROM session WHERE task_id=? AND state IN ('configuring','ready','stopping')",
            task_id,
        ),
        409,
        "SESSION_BUSY",
        "请先停止该任务的设备会话",
    )
    scene = find(cx, "job", task["job_id"])["scene_version_id"]
    editable(cx, scene)
    require(
        task["active_plan_version_id"] == base, 409, "PLAN_CHANGED", "当前计划已更新"
    )
    return task, scene


@router.post("/tasks/{task_id}/plans")
def revise(request: Request, task_id: str, data: Revision):
    def apply(cx, _):
        task, _ = for_change(request, cx, task_id, data.base_plan_version_id)
        validate_visits(
            location_ids(cx, find(cx, "job", task["job_id"])),
            data.stations,
            task["radio"]["rx"],
        )
        result = draft(cx, task, data.stations, data.reason, data.plan_input)
        cx.execute(
            "UPDATE task SET version=version+1,updated_at=? WHERE task_id=?",
            (now(), task_id),
        )
        return Change(
            "plan.created",
            task_id,
            {**result, "version": task["version"] + 1, "url": request.url.path},
            201,
        )

    return command(request, data, apply)


@router.post("/tasks/{task_id}/publish-plan")
def publish(request: Request, task_id: str, data: Publish):
    def apply(cx, _):
        _task, _scene = for_change(request, cx, task_id, data.base_plan_version_id)
        plan = find(cx, "plan_version", data.plan_version_id)
        require(
            plan["task_id"] == task_id
            and plan["state"] == "draft"
            and plan["preview_hash"] == data.preview_hash
            and plan["base_plan_version_id"] == data.base_plan_version_id,
            409,
            "PLAN_CHANGED",
            "草稿或原始计划已更新",
        )
        if data.base_plan_version_id:
            for old in station_rows(cx, data.base_plan_version_id):
                if old["first_triggered_at"] is not None:
                    new = station_rows(
                        cx, data.plan_version_id, station_id=old["station_id"]
                    )
                    require(
                        new
                        and new[0]["rx"] == old["rx"]
                        and new[0]["required"] == old["required"],
                        409,
                        "STATION_LOCKED",
                        "已执行站次不能改动",
                    )
        cx.execute(
            "UPDATE plan_version SET state='published' WHERE plan_version_id=?",
            (data.plan_version_id,),
        )
        cx.execute(
            "UPDATE task SET active_plan_version_id=?,version=version+1,updated_at=? WHERE task_id=?",
            (data.plan_version_id, now(), task_id),
        )
        return Change("plan.published", task_id, detail_task(cx, task_id))

    return command(request, data, apply)


def station_rows(cx, plan_id, after=0, limit=10000, station_id=None, ordinals=None):
    selected = json.dumps(ordinals) if ordinals is not None else None
    data = rows(
        cx,
        """WITH page AS (SELECT * FROM plan_station WHERE plan_version_id=? AND ordinal>?
             AND (? IS NULL OR station_id=?)
             AND (? IS NULL OR ordinal IN (SELECT value FROM json_each(?)))
             ORDER BY ordinal LIMIT ?)
        SELECT s.*,p.ordinal,p.plan_version_id,p.instruction,p.required,r.role,r.note,r.orientation,
            l.location_id,l.code,l.x,l.y,l.z,l.reference,l.orientation AS default_orientation
        FROM page p JOIN station s USING(station_id) JOIN station_rx r USING(plan_version_id,station_id)
        JOIN location l USING(location_id) ORDER BY ordinal,r.role""",
        plan_id,
        after,
        station_id,
        station_id,
        selected,
        selected,
        limit,
    )
    visits = {}
    for row in data:
        item = {
            key: row.pop(key)
            for key in ("location_id", "code", "reference", "role", "note")
        }
        item["xyz_m"] = [row.pop(k) for k in "xyz"]
        item["orientation"] = json.loads(row.pop("orientation") or "null")
        item["default_orientation"] = json.loads(
            row.pop("default_orientation") or "null"
        )
        row["required"] = bool(row["required"])
        visit = visits.setdefault(row["station_id"], {**row, "rx": []})
        visit["rx"].append(item)
    return list(visits.values())


@router.get("/plans/{plan_id}/stations")
def stations(
    request: Request,
    plan_id: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    ordinal: Annotated[list[int] | None, Query(max_length=200)] = None,
):
    with read(request) as (cx, _):
        find(cx, "plan_version", plan_id)
        page = station_rows(cx, plan_id, cursor, limit + 1, ordinals=ordinal)
        return {
            "items": page[:limit],
            "has_more": len(page) > limit,
            "next_cursor": page[limit - 1]["ordinal"] if len(page) > limit else None,
        }


@router.get("/plans/{plan_id}/stations.csv")
def export_csv(request: Request, plan_id: str):
    with read(request) as (cx, _):
        find(cx, "plan_version", plan_id)
        page = station_rows(cx, plan_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["code", "x", "y", "z", "role", "station_code", "note"])

    def safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    for v in page:
        for p in v["rx"]:
            writer.writerow(
                [
                    safe(p["code"]),
                    *p["xyz_m"],
                    safe(p["role"]),
                    v["ordinal"],
                    safe(p["note"]),
                ]
            )
    return Response(
        buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="stations_m.csv"'},
    )


def station_info(cx, key):
    s = find(cx, "station", key)
    task = find(cx, "task", s["task_id"])
    result = station_rows(cx, task["active_plan_version_id"], station_id=key)
    require(result, 409, "PLAN_CHANGED", "该站不属于当前活动计划")
    return result[0]


@router.get("/stations/{key}")
def view_station(request: Request, key: str):
    with read(request) as (cx, _):
        s = station_info(cx, key)
        task = detail_task(cx, s["task_id"])
        tx = find(cx, "tx_site", task["tx_site_id"])
        s["tx"] = {"code": tx["code"], "xyz_m": [tx[k] for k in "xyz"]}
        s["task"] = task
        return s


@router.post("/stations/{key}/skip")
@router.post("/stations/{key}/resume")
def mark(request: Request, key: str, data: Skip):
    def apply(cx, _):
        station = station_info(cx, key)
        match(request, station)
        require(
            not one(
                cx,
                "SELECT 1 FROM run WHERE station_id=? AND state IN ('settling','arming','recording','draining','finalizing')",
                key,
            ),
            409,
            "RUN_BUSY",
            "当前站正在录制",
        )
        task = find(cx, "task", station["task_id"])
        editable(cx, find(cx, "job", task["job_id"])["scene_version_id"])
        require(
            station["plan_version_id"] == data.plan_version_id,
            409,
            "PLAN_CHANGED",
            "计划已更新",
        )
        skip = request.url.path.endswith("/skip")
        require(
            skip != bool(station["skip_reason"]),
            409,
            "STATE_CHANGED",
            "当前状态不支持该操作",
        )
        cx.execute(
            "UPDATE station SET version=version+1,updated_at=?,skip_reason=? WHERE station_id=?",
            (now(), data.reason if skip else None, key),
        )
        return Change(
            "station.skipped" if skip else "station.resumed", key, station_info(cx, key)
        )

    return command(request, data, apply)


@router.get("/coverage")
def coverage(
    request: Request,
    task_id: str | None = None,
    job_id: str | None = None,
    project_id: str | None = None,
):
    with read(request) as (cx, _):
        require(
            sum(bool(v) for v in (task_id, job_id, project_id)) == 1,
            422,
            "BAD_INPUT",
            "请指定一个任务或项目",
        )
        values = one(
            cx,
            """WITH visits AS (SELECT s.skip_reason,s.first_triggered_at,
            EXISTS(SELECT 1 FROM run r JOIN package g USING(run_id) WHERE r.station_id=s.station_id AND g.status='accepted') AS done,
            EXISTS(SELECT 1 FROM run r JOIN package g USING(run_id) WHERE r.station_id=s.station_id AND g.status='pending_review') AS pending
            FROM plan_station p JOIN task t ON t.active_plan_version_id=p.plan_version_id
            JOIN station s ON p.station_id=s.station_id JOIN job j ON j.job_id=t.job_id
            JOIN scene_version v ON v.scene_version_id=j.scene_version_id
            WHERE p.required AND (? IS NULL OR t.task_id=?) AND (? IS NULL OR j.job_id=?)
            AND (? IS NULL OR v.project_id=?))
            SELECT count(*) AS required, count(*) FILTER(WHERE done) AS completed,
            count(*) FILTER(WHERE NOT done AND pending) AS pending_review,
            count(*) FILTER(WHERE NOT done AND NOT pending AND skip_reason IS NOT NULL) AS skipped,
            count(*) FILTER(WHERE NOT done AND NOT pending AND skip_reason IS NULL AND first_triggered_at IS NULL) AS unvisited,
            count(*) FILTER(WHERE NOT done AND NOT pending AND skip_reason IS NULL AND first_triggered_at IS NOT NULL) AS retry
            FROM visits""",
            task_id,
            task_id,
            job_id,
            job_id,
            project_id,
            project_id,
        )
        return values
