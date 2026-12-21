"""Read only saved metadata. Search, CSV and the spatial view share the same filters."""

import csv
import io
import json
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import queues, recovery, route_plan
from .http import Body, Change, Label, command, csrf, find, read, require
from .management import FIELDS, ITEM_ANNOTATIONS, JOINS, text_filter
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter(prefix="/catalog")


class Filters(Body):
    project_id: str = ""
    job_id: str = ""
    task_id: str = ""
    package_id: str = ""
    plan_version_id: str = ""
    scene_version_id: str = ""
    direction: Literal["", "DL", "UL"] = ""
    role: str = ""
    status: str = ""
    channel: int | None = None
    phy: str = ""
    z: float | None = None
    after: int | None = None
    before: int | None = None
    tx: str = ""
    rx: str = ""
    q: str = ""
    batch: str = ""
    device: str = ""
    template: Literal["", "yes", "no", "mixed", "unknown"] = ""
    min_rssi: float | None = None
    min_snr: float | None = None
    min_corr: float | None = None


class Search(Body):
    filters: Filters = Field(default_factory=Filters)
    sort: Literal["triggered_at", "location_code", "rssi", "snr", "corr", "ordinal"] = (
        "triggered_at"
    )
    descending: bool = True
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=40, ge=1, le=200)


class Saved(Body):
    name: Label
    filters: Filters


@router.get("/filters")
def saved(request: Request):
    with read(request) as (cx, who):
        result = rows(
            cx,
            "SELECT * FROM saved_filter WHERE operator_id=? ORDER BY created_at DESC",
            who["operator_id"],
        )
        return {
            "items": [
                {"name": r["name"], "filters": json.loads(r["spec"])} for r in result
            ]
        }


@router.post("/filters")
def remember(request: Request, data: Saved):
    def apply(cx, who):
        key = uid()
        cx.execute(
            "INSERT OR REPLACE INTO saved_filter VALUES(?,?,?,?,?)",
            (
                key,
                who["operator_id"],
                data.name,
                encode(data.filters.model_dump()),
                now(),
            ),
        )
        return Change("catalog.saved", key, {"name": data.name})

    return command(request, data, apply)


# A release exports only spec.roles. Keep its frozen selections separate from
# the current review and aggregate before joining so each Item still has one row.
QUERY = f"""
WITH snapshots AS MATERIALIZED (
 SELECT e.release_id,e.revision_no,e.created_at,e.dataset_id,e.dataset_version,
        json_extract(e.snapshot,'$.spec.name') dataset_name,
        json_extract(e.snapshot,'$.spec.roles') roles,
        json_extract(e.snapshot,'$.spec.recipe.processing.template') applied,
        json_extract(e.snapshot,'$.template_digest') template_digest,
        json_extract(e.snapshot,'$.groups') groups_json
 FROM visible_release e JOIN work w USING(work_id) WHERE w.state='ready'
), published AS MATERIALIZED (
 SELECT json_extract(c.value,'$.package_id') package_id,lane.value role,
        CASE WHEN min(e.applied)<>max(e.applied) THEN 'mixed'
             WHEN max(e.applied)=1 THEN 'yes' WHEN max(e.applied)=0 THEN 'no' ELSE 'unknown' END template,
        json_group_array(json_object(
            'release_id',e.release_id,'release_revision',e.revision_no,'created_at',e.created_at,
            'dataset_id',e.dataset_id,'dataset_name',e.dataset_name,'dataset_version',e.dataset_version,
            'review_id',json_extract(c.value,'$.review_id'),'review_revision',frozen.revision_no,
            'round_no',json_extract(c.value,'$.round_no'),
            'template',CASE e.applied WHEN 1 THEN 'yes' WHEN 0 THEN 'no' ELSE 'unknown' END,
            'template_digest',e.template_digest
        ) ORDER BY e.created_at DESC,e.release_id DESC) publications
 FROM snapshots e,json_each(e.groups_json) group_row,json_each(group_row.value,'$.cells') c,
      json_each(e.roles) lane
 LEFT JOIN review frozen ON frozen.review_id=json_extract(c.value,'$.review_id')
                        AND frozen.package_id=json_extract(c.value,'$.package_id')
 GROUP BY 1,2
), catalog AS (
 SELECT {",".join(FIELDS)},p.archived,t.active_plan_version_id,pv.revision_no AS revision,
        i.item_id AS id,i.role,i.device_id,i.record_count,i.valid_count,i.note,g.note AS package_note,
        i.version,g.version AS package_version,i.location_id,l.x,l.y,l.z,r.session_id,r.run_id,
        coalesce(d.alias,d.label) AS alias,d.physical_id,d.firmware_id,txd.label tx_label,txd.alias tx_alias,
        txd.device_id tx_device_id,txd.physical_id tx_physical_id,s.skip_reason,
        t.tx_device_id bs_device_id,ue.device_id ue_device_id,bs.label bs_label,ue.label ue_label,
        CASE WHEN r.leg='DL' THEN x.code ELSE l.code END signal_tx_code,
        CASE WHEN r.leg='DL' THEN l.code ELSE x.code END signal_rx_code,
        json_extract(sd.mapping,'$.boot_id') AS boot_id,
        json_extract(t.radio,'$.phy') phy,t.center_hz,json_extract(t.radio,'$.ltf') ltf,
        rv.revision_no review_revision,rv.review_id,qq.algorithm,qq.quality_id,
        json_extract(qq.metrics,'$.rssi_dbm.median') rssi,
        json_extract(qq.metrics,'$.rssi_dbm.median')-json_extract(qq.metrics,'$.noise_dbm.median') snr,
        json_extract(qq.metrics,'$.correlation.p05') corr,json_extract(qq.metrics,'$.reference') reference,
        coalesce(json_extract(qq.metrics,'$.first'),1) first_packet,
        json_extract(qq.metrics,'$.count') packet_count,
        {ITEM_ANNOTATIONS} AS annotations,
        coalesce(pub.template,'unknown') AS template,coalesce(pub.publications,'[]') AS publications
 FROM {" ".join(JOINS)}
 JOIN plan_version pv ON pv.plan_version_id=r.plan_version_id JOIN device bs ON bs.device_id=t.tx_device_id
 JOIN task_rx role_slot ON role_slot.task_id=t.task_id AND role_slot.role=i.role
 JOIN device ue ON ue.device_id=role_slot.device_id
 JOIN device txd ON txd.device_id=CASE WHEN r.leg='DL' THEN bs.device_id ELSE ue.device_id END
 LEFT JOIN session_device sd ON sd.session_id=r.session_id AND sd.device_id=i.device_id
 LEFT JOIN review rv ON rv.review_id=(SELECT review_id FROM review WHERE package_id=g.package_id ORDER BY revision_no DESC LIMIT 1)
 LEFT JOIN review_quality rq ON rq.review_id=rv.review_id AND rq.item_id=i.item_id
 LEFT JOIN quality qq ON qq.quality_id=CASE WHEN rv.review_id IS NOT NULL THEN rq.quality_id ELSE
   (SELECT quality_id FROM quality WHERE item_id=i.item_id ORDER BY quality_id DESC LIMIT 1) END
 LEFT JOIN published pub ON pub.package_id=g.package_id AND pub.role=i.role
 WHERE {{search}}
) """
FIELDS_SEARCH = {
    "tx": "tx_code bs_label bs_device_id",
    "rx": "location_code role ue_label ue_device_id",
    "batch": "run_id session_id boot_id",
    "device": "alias physical_id device_id firmware_id device_label tx_label tx_alias tx_device_id tx_physical_id",
}


def query(f, ids=None):
    clause, values = text_filter("items", f.q)
    conditions = ["1"]
    for k, v in f.model_dump(exclude={"q"}).items():
        if v is None or v == "":
            continue
        if k in FIELDS_SEARCH:
            fields = FIELDS_SEARCH[k].split()
            conditions.append(
                "(" + " OR ".join(f"instr(lower({x}),lower(?))" for x in fields) + ")"
            )
            values.extend([v] * len(fields))
        elif k == "template" and v in ("yes", "no"):
            # A lane with both types of export belongs in either historical search.
            conditions.append("template IN (?, 'mixed')")
            values.append(v)
        else:
            conditions.append(
                {
                    "after": "triggered_at>=?",
                    "before": "triggered_at<?",
                    "min_rssi": "rssi>=?",
                    "min_snr": "snr>=?",
                    "min_corr": "corr>=?",
                }.get(k, k + "=?")
            )
            values.append(v)
    if ids is not None:
        conditions.append("id IN (SELECT value FROM json_each(?))")
        values.append(encode(ids))
    return (
        QUERY.format(search=clause),
        " FROM catalog WHERE " + " AND ".join(conditions),
        values,
    )


def order(data):
    return f" ORDER BY {data.sort} {'DESC' if data.descending else 'ASC'} NULLS LAST,id DESC"


def with_publications(row):
    row["publications"] = json.loads(row["publications"])
    return row


@router.post("/search")
def search(request: Request, data: Search):
    source, tail, args = query(data.filters)
    with read(request) as (cx, _):
        return {
            **one(
                cx,
                source
                + "SELECT count(*) total,count(DISTINCT package_id) packages"
                + tail,
                *args,
            ),
            "items": [
                with_publications(row)
                for row in rows(
                    cx,
                    source + "SELECT *" + tail + order(data) + " LIMIT ? OFFSET ?",
                    *args,
                    data.limit,
                    data.offset,
                )
            ],
        }


class Space(Body):
    filters: Filters
    item_id: Label


@router.post("/space")
def space(request: Request, data: Space):
    source, tail, args = query(data.filters)
    with read(request) as (cx, _):
        pin = one(cx, source + "SELECT *" + tail + " AND id=?", *args, data.item_id)
        require(pin, 409, "FILTER_CHANGED", "选中记录已不在筛选范围内")
        plan, role, height = pin["plan_version_id"], pin["role"], pin["z"]
        points = rows(
            cx,
            """SELECT s.station_id,s.ordinal,l.code,l.location_id,l.x,l.y,l.z FROM plan_station s
            JOIN station_rx r USING(station_id,plan_version_id) JOIN location l USING(location_id)
            WHERE s.plan_version_id=? AND r.role=? AND l.z=? ORDER BY ordinal""",
            plan,
            role,
            height,
        )
        history = rows(
            cx,
            source
            + """SELECT id,package_id,station_id,ordinal,session_id,run_id,status,triggered_at,rssi,snr,corr,
           reference,first_packet,packet_count,algorithm,review_id,review_revision,template,publications"""
            + tail
            + " AND direction=? AND plan_version_id=? AND role=? AND z=? ORDER BY triggered_at DESC,id DESC",
            *args,
            pin["direction"],
            plan,
            role,
            height,
        )
        grouped = {}
        for h in history:
            grouped.setdefault(h["station_id"], []).append(with_publications(h))
        for point in points:
            point["history"] = grouped.get(point["station_id"], [])
        tx = find(cx, "tx_site", pin["tx_site_id"])
        return {
            "scope": with_publications(pin),
            "tx": {k: tx[k] for k in ("x", "y", "z", "code")},
            "points": points,
        }


class Batch(Search):
    operation: Literal["csv", "note", "retake", "recycle"]
    ids: list[Label] | None = None
    note: str = Field(default="", max_length=1000)
    token: str = ""


def assess(cx, who, request, data, expiry):
    source, tail, args = query(data.filters, data.ids)
    entries = rows(cx, source + "SELECT *" + tail + order(data), *args)
    require(entries, 409, "EMPTY", "没有符合条件的记录")
    require(
        data.ids is None or len(set(data.ids)) == len(entries),
        409,
        "FILTER_CHANGED",
        "勾选已失效，请重新选择",
    )
    selected, blocked, groups, plans = {}, [], {}, []
    op = data.operation
    for row in entries:
        pid = row["package_id"]
        if op == "csv":
            selected[row["id"]] = row
            continue
        if row["status"] == "collecting" or row["archived"] and op != "recycle":
            blocked.append([row["id"], "正在采集或项目已归档"])
            continue
        if op == "retake":
            if (
                row["plan_version_id"] != row["active_plan_version_id"]
                or row["skip_reason"]
            ):
                blocked.append([row["id"], "计划已变化或已跳过"])
                continue
            selected[row["station_id"]] = row
        else:
            selected[pid] = row
    if op == "retake":
        for row in selected.values():
            groups.setdefault(row["job_id"], {}).setdefault(row["task_id"], []).append(
                row["station_id"]
            )
        for job, tasks in groups.items():
            report = route_plan.preview(
                cx,
                job,
                route_plan.Scope(
                    task_ids=list(tasks),
                    station_ids=[s for v in tasks.values() for s in v],
                    gaps_only=False,
                ),
            )
            plans.append(report)
            for name, n in report["excluded"].items():
                blocked.append([job, f"{name} · {n} 站"])
    if op == "recycle":
        seen = set()
        for pid in selected:
            plan = recovery.inspect(cx, "packages", pid)
            if plan.blocked:
                blocked.append([pid, plan.blocked])
            if seen.intersection(plan.ids["queue"]):
                blocked.append([pid, "同一队列被多个范围引用，请先处理该队列"])
            seen.update(plan.ids["queue"])
            plans.append(plan)
    aligned = [p.signature if op == "recycle" else p["preview_hash"] for p in plans]
    proof = csrf(
        request,
        encode(
            [
                expiry,
                who["client_id"],
                who["operator_id"],
                data.model_dump(exclude={"token"}),
                digest(encode(entries)),
                aligned,
            ]
        ),
    )
    affected = len(selected) if op != "retake" else sum(p["groups"] for p in plans)
    summary = {
        "items": len(entries),
        "affected": affected,
        "jobs": len(groups),
        "blocked": blocked,
        "lanes": sum(p["counts"]["items"] for p in (plan.summary for plan in plans))
        if op == "recycle"
        else 0,
        "impacts": [p.summary for p in plans] if op == "recycle" else [],
        "token": str(expiry) + "." + proof,
    }
    return summary, selected, plans


@router.post("/preview")
def preview(request: Request, data: Batch):
    with read(request) as (cx, who):
        return assess(cx, who, request, data, now() + recovery.PREVIEW_MS)[0]


def safe(value):
    if value is None:
        return "未记录"
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def csv_text(entries):
    buf = io.StringIO(newline="")
    keys = list(next(iter(entries.values())))
    writer = csv.writer(buf)
    writer.writerow(
        [
            {
                "rssi": "rssi_dBm",
                "snr": "estimated_snr_dB",
                "corr": "correlation_P05",
                "triggered_at": "time_UTC",
                "publications": "publications_json",
                "x": "x_m",
                "y": "y_m",
                "z": "z_m",
            }.get(k, k)
            for k in keys
        ]
        + ["loss_rate", "delay_spread_ns"]
    )
    for r in entries.values():
        stamp = datetime.fromtimestamp(r["triggered_at"] / 1000, UTC).isoformat()
        writer.writerow(
            [safe(v) for v in dict(r, triggered_at=stamp).values()]
            + ["未记录发射总数", "暂无统一 PDP 口径"]
        )
    return "\ufeff" + buf.getvalue()


def confirmed(cx, who, request, data):
    ts = data.token.partition(".")[0]
    require(
        ts.isascii() and ts.isdecimal() and len(ts) <= 16 and now() < int(ts),
        409,
        "PREVIEW_EXPIRED",
        "请重新预览",
    )
    result, selected, plans = assess(cx, who, request, data, int(ts))
    require(
        result["token"] == data.token and not result["blocked"],
        409,
        "SCOPE_CHANGED",
        "影响范围已改变或包含受阻项，请重新筛选",
    )
    return selected, plans


@router.post("/execute")
def execute(request: Request, data: Batch):
    if data.operation == "csv":
        with read(request) as (cx, who):
            selected, _ = confirmed(cx, who, request, data)
            return {"csv": csv_text(selected), "count": len(selected)}

    def apply(cx, who):
        selected, plans = confirmed(cx, who, request, data)
        keys = []
        if data.operation == "retake":
            for plan in plans:
                change = queues.create(cx, who, plan["job_id"], plan)
                keys.append(change.entity_id)
                emit(cx, change.kind, change.entity_id, 1)
        elif data.operation == "note":
            require(data.note.strip(), 422, "NOTE_REQUIRED", "请填写备注")
            for pid in selected:
                prior = cx.execute(
                    "SELECT max(annotation_id) FROM annotation WHERE package_id=?",
                    (pid,),
                ).fetchone()[0]
                cx.execute(
                    "INSERT INTO annotation VALUES(?,?,?,NULL,NULL,?,?,?,?,?)",
                    (
                        uid(),
                        pid,
                        prior,
                        data.note.strip(),
                        who["operator_id"],
                        who["client_id"],
                        who["display_name"],
                        now(),
                    ),
                )
                cx.execute(
                    "UPDATE package SET version=version+1 WHERE package_id=?", (pid,)
                )
                keys.append(pid)
        else:
            require(
                0 < len(data.note.strip()) <= 160,
                422,
                "NOTE_REQUIRED",
                "请填写回收原因（最多 160 字）",
            )
            keys = [
                recovery.store_plan(cx, who, p, data.note.strip())["recycle_id"]
                for p in plans
            ]
        return Change(
            "catalog." + data.operation, uid(), {"count": len(keys), "ids": keys}
        )

    return command(request, data, apply)
