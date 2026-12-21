"""Read-only coverage, lab overview and per-operator navigation hints."""

import shutil
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Literal

from fastapi import APIRouter, Query, Request

from . import inventory
from .http import Body, Change, Label, command, find, read, require
from .store import digest, encode, now, one, rows

router = APIRouter()
ACTIVE = "('settling','arming','recording','draining','finalizing')"
LAB_ZONE = timezone(timedelta(hours=8))
ESTIMATE_SAMPLES = 5
Status = Literal[
    "all",
    "gaps",
    "completed",
    "pending_review",
    "skipped",
    "unvisited",
    "retry",
    "busy",
]

# A published revision retains a triggered station's identity and placement.
# Aggregate repeat runs once, before joining receiver roles into a layout.
BASE = f"""
WITH required AS (
 SELECT p.station_id,p.ordinal,p.plan_version_id,s.skip_reason,s.first_triggered_at,
        t.task_id,t.job_id,t.tx_site_id,t.tx_device_id,t.install,v.project_id,
        CASE json_extract(t.radio,'$.direction')
          WHEN 'UL' THEN json_array_length(t.radio,'$.rx')
          WHEN 'BOTH' THEN 1+json_array_length(t.radio,'$.rx') ELSE 1 END required_groups
 FROM plan_station p JOIN visible_task t ON t.active_plan_version_id=p.plan_version_id
 JOIN visible_station s USING(station_id) JOIN visible_job j ON j.job_id=t.job_id
 JOIN visible_scene_version v ON v.scene_version_id=j.scene_version_id
 WHERE p.required {{where}}
), activity AS (
 SELECT r.station_id,count(g.package_id) recordings,
        count(*) FILTER(WHERE g.status='accepted') passed,
        count(DISTINCT r.leg) FILTER(WHERE g.status='accepted') passed_groups,
        count(*) FILTER(WHERE g.status='pending_review') reviews,
        max(r.state IN {ACTIVE}) busy,
        max(g.package_id) latest_id,max(r.created_at) last_at
 FROM required d JOIN visible_run r USING(station_id) LEFT JOIN visible_package g USING(run_id)
 GROUP BY r.station_id
), cells AS (
 SELECT d.*, coalesce(a.recordings,0) recordings,coalesce(a.passed,0) passed,
        coalesce(a.reviews,0) reviews,coalesce(a.busy,0) busy,
        a.latest_id,a.last_at,g.status latest_status,g.matched,
        CASE WHEN a.passed_groups=d.required_groups THEN 'completed' WHEN a.reviews>0 THEN 'pending_review'
             WHEN d.skip_reason IS NOT NULL THEN 'skipped'
             WHEN d.first_triggered_at IS NULL THEN 'unvisited' ELSE 'retry' END state
 FROM required d LEFT JOIN activity a USING(station_id)
 LEFT JOIN visible_package g ON g.package_id=a.latest_id
)
"""
COUNTS = """
 count(*) required,
 count(*) FILTER(WHERE state='completed') completed,
 count(*) FILTER(WHERE state='pending_review') pending_review,
 count(*) FILTER(WHERE state='skipped') skipped,
 count(*) FILTER(WHERE state='unvisited') unvisited,
 count(*) FILTER(WHERE state='retry') retry"""
EXTRA = """,
 count(*) FILTER(WHERE busy) busy_count,
 count(*) FILTER(WHERE NOT busy AND state IN ('unvisited','retry')) gaps"""
SCOPE = {"task_id": "t.task_id", "job_id": "t.job_id", "project_id": "v.project_id"}


def totals(cx, **scope):
    name, value = next((k, v) for k, v in scope.items() if v)
    return one(
        cx,
        BASE.format(where="AND " + SCOPE[name] + "=?")
        + " SELECT "
        + COUNTS
        + " FROM cells",
        value,
    )


def cursor(cx, store):
    return {
        "event_id": one(cx, "SELECT coalesce(max(event_id),0) n FROM event")["n"],
        "hub_epoch": store.epoch,
    }


def review_backlog(cx, job_id=None):
    """Use the same visible Package set and order as recording.pending.

    A pending optional capture (even in an archived project) blocks another
    run. It must be reachable without changing required coverage denominators.
    """
    backlog = rows(
        cx,
        """SELECT t.job_id,count(*) n,min(p.package_id) first_id
           FROM visible_package p JOIN run r USING(run_id)
           JOIN station s USING(station_id) JOIN task t USING(task_id)
           WHERE p.status='pending_review' AND (? IS NULL OR t.job_id=?)
           GROUP BY t.job_id ORDER BY first_id""",
        job_id,
        job_id,
    )
    if not backlog:
        return {}, None
    first = one(
        cx,
        """SELECT p.package_id,r.station_id,t.task_id,t.name task_name,j.job_id,j.name job_name,
                  pr.name project_name,pr.archived,ps.ordinal,ps.required,q.queue_id
           FROM visible_package p JOIN run r USING(run_id) JOIN station s USING(station_id)
           JOIN task t USING(task_id) JOIN job j USING(job_id)
           JOIN scene_version v USING(scene_version_id) JOIN project pr USING(project_id)
           JOIN plan_station ps ON ps.plan_version_id=r.plan_version_id AND ps.station_id=r.station_id
           LEFT JOIN queue_attempt a ON a.run_id=r.run_id LEFT JOIN queue_line l ON l.line_id=a.line_id
           LEFT JOIN visible_queue q ON q.queue_id=l.queue_id WHERE p.package_id=?""",
        backlog[0]["first_id"],
    )
    return {row["job_id"]: row["n"] for row in backlog}, first


def storage_usage(cx):
    # A file referenced by two different batches only occupies its bytes once.
    # A live usage keeps it shared even when the other owners are all hidden.
    return one(
        cx,
        """WITH retired AS (
             SELECT u.asset_id,count(*) n FROM hidden h JOIN asset_usage u
               ON u.owner_type=h.kind AND u.owner_id=h.entity_id GROUP BY u.asset_id
           ), usage AS (
             SELECT a.size_bytes,r.n=(SELECT count(*) FROM asset_usage x
                   WHERE x.asset_id=a.asset_id) exclusively_retired
             FROM retired r JOIN asset a USING(asset_id)
           )
           SELECT (SELECT coalesce(sum(size_bytes),0) FROM asset) bytes,
             (SELECT count(*) FROM visible_release WHERE sha256 IS NOT NULL) releases,
             (SELECT coalesce(sum(size_bytes),0) FROM visible_release WHERE sha256 IS NOT NULL) release_bytes,
             (SELECT count(*) FROM recycle WHERE state='stored') recycle_batches,
             coalesce(sum(size_bytes) FILTER(WHERE exclusively_retired),0) recycled_bytes,
             coalesce(sum(size_bytes) FILTER(WHERE NOT exclusively_retired),0) shared_bytes
           FROM usage""",
    )


@router.get("/jobs/{key}/coverage")
def matrix(
    request: Request,
    key: str,
    tx_site_id: str | None = None,
    task_id: str | None = None,
    state: Status = "all",
    offset: int = Query(0, ge=0),
    limit: int = Query(32, ge=1, le=100),
):
    with read(request) as (cx, _):
        job = find(cx, "job", key)
        tasks = rows(
            cx,
            """SELECT t.task_id,t.name,t.tx_site_id,x.code tx_code,t.channel,
             coalesce(json_extract(t.radio,'$.direction'),'DL') direction,json_extract(t.radio,'$.phy') phy,t.active_plan_version_id plan_version_id
             FROM visible_task t JOIN visible_tx_site x USING(tx_site_id)
             WHERE t.job_id=? AND t.active_plan_version_id IS NOT NULL
             ORDER BY x.code,t.channel,t.mode_id,t.task_id""",
            key,
        )
        selected = [
            t
            for t in tasks
            if (not task_id or t["task_id"] == task_id)
            and (not tx_site_id or t["tx_site_id"] == tx_site_id)
        ]
        require(
            selected or not (tx_site_id or task_id),
            409,
            "PLAN_CHANGED",
            "任务或 BS 点已更新，请返回完整看板",
        )
        base = BASE.format(where="AND t.job_id=?")
        all_counts = one(cx, base + " SELECT " + COUNTS + EXTRA + " FROM cells", key)
        waiting, pending = review_backlog(cx, key)
        all_counts["pending_packages"] = waiting.get(key, 0)
        filters = {
            "all": "1",
            "gaps": "NOT busy AND state IN ('retry','unvisited')",
            "busy": "busy",
            "pending_review": "reviews>0",
        }
        condition = filters.get(state, "state=?")
        # Equal coordinates alone never identify a layout. Keep repeated
        # requirements in the same task as separate rows.
        query = (
            base
            + """
        , layouts AS (
          SELECT c.*,json_array(c.tx_site_id,c.tx_device_id,c.install,
              (SELECT json_group_array(json_array(s.role,b.device_id,s.location_id,
                 coalesce(s.orientation,l.orientation)) ORDER BY s.role)
               FROM station_rx s JOIN visible_location l USING(location_id)
               JOIN task_rx b ON b.task_id=c.task_id AND b.role=s.role
               WHERE s.station_id=c.station_id AND s.plan_version_id=c.plan_version_id)
             ) placement
          FROM cells c WHERE (? IS NULL OR c.tx_site_id=?) AND (? IS NULL OR c.task_id=?)
        ), ranked AS (
          SELECT *,row_number() OVER (PARTITION BY task_id,placement ORDER BY ordinal) occurrence
          FROM layouts
        ), positions AS (
          SELECT placement,occurrence,min(ordinal) ordinal,min(station_id) row_key,
             count(*) units,min(state='completed') done,max("""
            + condition
            + """) show_row
          FROM ranked GROUP BY placement,occurrence
        ), visible AS (
          SELECT * FROM positions WHERE show_row ORDER BY ordinal,placement,occurrence
          LIMIT ? OFFSET ?
        ), page AS (
          SELECT c.*,r.row_key,r.ordinal row_no FROM visible r
          JOIN ranked c USING(placement,occurrence)
        )
        SELECT (SELECT count(*) FROM positions WHERE show_row) row_count,
            (SELECT count(*) FROM positions) placements,
            (SELECT coalesce(sum(done),0) FROM positions) complete_placements,
            (SELECT count(*) FROM ranked) units,
            (SELECT count(*) FROM ranked WHERE state='completed') complete_units,
            (SELECT count(*) FROM ranked WHERE NOT busy AND state IN ('unvisited','retry')) gaps,
            c.row_key,c.task_id,c.station_id,c.ordinal,c.plan_version_id,c.tx_site_id,
            c.passed,c.reviews,c.busy,c.recordings,c.state,c.latest_id,c.latest_status,c.matched,c.last_at,c.skip_reason,
            x.role,l.code,l.x,l.y,l.z
        FROM (SELECT 1) LEFT JOIN page c ON 1 LEFT JOIN station_rx x USING(station_id,plan_version_id)
        LEFT JOIN visible_location l USING(location_id)
        ORDER BY c.row_no,c.placement,c.occurrence,c.task_id,x.role"""
        )
        result = rows(
            cx,
            query,
            key,
            tx_site_id,
            tx_site_id,
            task_id,
            task_id,
            *(() if state in filters else (state,)),
            limit,
            offset,
        )
        summary = {
            name: result[0][name]
            for name in (
                "row_count",
                "placements",
                "complete_placements",
                "units",
                "complete_units",
                "gaps",
            )
        }
        page = {}
        for cell in result:
            if not cell["station_id"]:
                continue
            row = page.setdefault(
                cell["row_key"],
                {
                    "row_key": cell["row_key"],
                    "tx_site_id": cell["tx_site_id"],
                    "points": {},
                    "cells": {},
                },
            )
            row["points"][cell["role"]] = {
                "code": cell["code"],
                "xyz_m": [cell[k] for k in "xyz"],
            }
            if cell["task_id"] not in row["cells"]:
                row["cells"][cell["task_id"]] = {
                    k: v
                    for k, v in cell.items()
                    if k not in summary
                    and k
                    not in ("row_key", "tx_site_id", "role", "code", "x", "y", "z")
                }
        return {
            "job_name": job["name"],
            "job_id": key,
            "tasks": tasks,
            "all": all_counts,
            "pending": pending,
            "scope": summary,
            "rows": list(page.values()),
            **cursor(cx, request.app.state.store),
        }


def remaining_time(cx, hint):
    """Estimate only unstarted work, never extrapolate across task or route changes."""
    if hint["action"] == "queue":
        remaining = rows(
            cx,
            """SELECT plan_version_id,leg,count(*) n
            FROM queue_line WHERE queue_id=? AND state IN ('waiting','failed','rejected')
            GROUP BY plan_version_id,leg""",
            hint["queue_id"],
        )
    elif hint["action"] == "station":
        remaining = rows(
            cx,
            BASE.format(where="AND t.task_id=?")
            + """, planned AS (
                SELECT c.station_id,c.plan_version_id,'DL' leg FROM cells c JOIN task t USING(task_id)
                WHERE NOT busy AND state IN ('retry','unvisited')
                AND coalesce(json_extract(t.radio,'$.direction'),'DL') != 'UL'
                UNION ALL
                SELECT c.station_id,c.plan_version_id,'UL:'||u.role FROM cells c
                JOIN task t USING(task_id) JOIN task_rx u USING(task_id)
                WHERE NOT busy AND state IN ('retry','unvisited')
                AND json_extract(t.radio,'$.direction') IN ('UL','BOTH')
            ) SELECT plan_version_id,leg,count(*) n FROM planned l
            WHERE NOT EXISTS (SELECT 1 FROM visible_run r JOIN visible_package p USING(run_id)
                WHERE r.station_id=l.station_id AND r.leg=l.leg AND p.status='accepted')
            GROUP BY plan_version_id,leg""",
            hint["task_id"],
        )
    else:
        return None
    if not remaining:
        return None
    # The config hash includes the actual route, hardware and capture target.
    # Use a single bounded sample per active plan. An unknown configuration
    # makes a combined estimate misleading, even if other groups are known.
    samples = rows(
        cx,
        """WITH ranked AS (
        SELECT r.plan_version_id,r.leg,s.config_hash,r.target_count,r.settle_ms,
               p.ended_at-r.created_at AS duration_ms,
               row_number() OVER (PARTITION BY r.plan_version_id,r.leg ORDER BY p.ended_at DESC,r.run_id DESC) AS rn
        FROM visible_run r JOIN visible_package p USING(run_id)
        JOIN session s USING(session_id)
        WHERE r.plan_version_id IN (SELECT value FROM json_each(?)) AND r.state='completed'
        ) SELECT * FROM ranked WHERE rn<=?""",
        encode([g["plan_version_id"] for g in remaining]),
        ESTIMATE_SAMPLES,
    )
    by_plan = {}
    for sample in samples:
        if (
            not sample["config_hash"]
            or (sample["duration_ms"] or 0) <= sample["settle_ms"]
        ):
            return None
        by_plan.setdefault((sample["plan_version_id"], sample["leg"]), []).append(
            sample
        )
    total = 0
    for group in remaining:
        recent = by_plan.get((group["plan_version_id"], group["leg"]), [])
        if (
            len(recent) != ESTIMATE_SAMPLES
            or len(
                {(s["config_hash"], s["target_count"], s["settle_ms"]) for s in recent}
            )
            != 1
        ):
            return None
        total += group["n"] * median(s["duration_ms"] for s in recent)
    return {
        "groups": sum(g["n"] for g in remaining),
        "duration_ms": total,
        "samples_per_plan": ESTIMATE_SAMPLES,
        "plans": len({g["plan_version_id"] for g in remaining}),
    }


def reminder(cx, operator_id):
    """Derive the next navigation target from durable actions. Never take a lease."""
    candidates = rows(
        cx,
        f"""
      WITH recent AS (
        SELECT r.updated_at stamp,r.station_id,r.plan_version_id,s.task_id,l.queue_id,
          r.state IN {ACTIVE} live,coalesce(p.status='pending_review',0) pending
        FROM run r JOIN station s USING(station_id)
        LEFT JOIN visible_package p USING(run_id) LEFT JOIN queue_attempt a USING(run_id)
        LEFT JOIN queue_line l USING(line_id) WHERE r.operator_id=?
        UNION ALL
        SELECT q.updated_at,l.station_id,l.plan_version_id,l.task_id,q.queue_id,
               q.owner IS NOT NULL,l.state='review'
        FROM queue q JOIN queue_line l ON l.line_id=(
           SELECT x.line_id FROM queue_line x JOIN queue_visit v USING(visit_id)
           WHERE x.queue_id=q.queue_id ORDER BY x.state='review' DESC,
           x.state IN ('recording','connecting') DESC,x.state!='accepted' DESC,v.ordinal,x.ordinal LIMIT 1)
        WHERE q.operator_id=? OR q.actor=?
        UNION ALL
        SELECT a.at,NULL,t.active_plan_version_id,t.task_id,NULL,0,0
        FROM audit a JOIN task t ON t.task_id=a.entity_id WHERE a.operator_id=? AND a.action='plan.published'
      )
      SELECT recent.*,t.name task_name,t.job_id,t.active_plan_version_id,j.name job_name,
        j.scene_version_id,v.project_id,p.name project_name,q.state queue_state,p.archived
      FROM recent LEFT JOIN visible_task t USING(task_id) LEFT JOIN visible_job j USING(job_id)
      LEFT JOIN visible_scene_version v USING(scene_version_id) LEFT JOIN visible_project p USING(project_id)
      LEFT JOIN visible_queue q USING(queue_id)
      ORDER BY live DESC,pending DESC,stamp DESC,queue_id DESC,task_id DESC LIMIT 1""",
        *(operator_id,) * 4,
    )
    if not candidates:
        return None
    hint = candidates[0]
    task = hint["task_id"]
    current = hint["active_plan_version_id"]
    # Keep the time of the last activity even when a task has been recycled.
    # Never offer an older unrelated task or expose a deleted target.
    recycled = hint["project_name"] is None or (
        hint["queue_id"] is not None and hint["queue_state"] is None
    )
    if (
        recycled
        or hint["archived"]
        or not current
        or current != hint["plan_version_id"]
        or (
            hint["queue_id"]
            and one(
                cx,
                """SELECT 1 FROM queue_line l JOIN visible_task t USING(task_id)
        WHERE l.queue_id=? AND l.plan_version_id IS NOT t.active_plan_version_id LIMIT 1""",
                hint["queue_id"],
            )
        )
    ):
        hint["action"] = "changed"
    elif hint["live"]:
        hint["action"] = "live"
    elif hint["pending"]:
        hint["action"] = "review"
    elif hint["queue_id"]:
        hint["action"] = "done" if hint["queue_state"] == "completed" else "queue"
    else:
        target = one(
            cx,
            BASE.format(where="AND t.task_id=?")
            + """
          SELECT station_id,reviews FROM cells WHERE (reviews>0 OR (NOT busy AND state IN ('retry','unvisited')))
          ORDER BY reviews>0 DESC,ordinal LIMIT 1""",
            task,
        )
        if target:
            hint["station_id"] = target["station_id"]
            hint["action"] = "review" if target["reviews"] else "station"
        else:
            hint["action"] = "done"
    if recycled:
        hint["progress"] = None
    elif hint["queue_id"]:
        hint["progress"] = one(
            cx,
            """SELECT count(*) required,count(*) FILTER(WHERE state='accepted') completed
            FROM queue_line WHERE queue_id=?""",
            hint["queue_id"],
        )
    else:
        hint["progress"] = totals(cx, task_id=task)
    hint["id"] = digest(
        str(
            (
                operator_id,
                hint["queue_id"],
                task,
                hint["station_id"],
                hint["stamp"],
                hint["action"],
            )
        )
    )
    if not hint["live"] and one(
        cx,
        "SELECT 1 FROM audit WHERE operator_id=? AND entity_id=? AND action='hint.hidden'",
        operator_id,
        hint["id"],
    ):
        return None
    if recycled:
        return {
            "id": hint["id"],
            "stamp": hint["stamp"],
            "action": "changed",
            "recycled": True,
            "live": False,
            "progress": None,
            "estimate": None,
        }
    hint["estimate"] = remaining_time(cx, hint)
    return hint


class Hide(Body):
    id: Label


@router.post("/overview/hide")
def hide(request: Request, data: Hide):
    def apply(cx, who):
        hint = reminder(cx, who["operator_id"])
        require(
            hint and hint["id"] == data.id and not hint["live"],
            409,
            "HINT_CHANGED",
            "任务已更新，请刷新",
        )
        return Change("hint.hidden", data.id, {"hidden": True})

    return command(request, data, apply)


@router.get("/overview")
def overview(request: Request):
    store = request.app.state.store
    with read(request) as (cx, who):
        base = BASE.format(
            where="AND v.project_id IN (SELECT project_id FROM visible_project WHERE archived=0)"
        )
        jobs = rows(
            cx,
            base
            + """ SELECT j.job_id,j.name,v.project_id,p.name project_name,j.scene_version_id,
          coalesce(stats.required,0) units,coalesce(stats.completed,0) completed,
          coalesce(stats.gaps,0) gaps,coalesce(stats.skipped,0) skipped
          FROM visible_job j JOIN visible_scene_version v USING(scene_version_id) JOIN visible_project p USING(project_id)
          LEFT JOIN (SELECT job_id,"""
            + COUNTS
            + EXTRA
            + """ FROM cells GROUP BY job_id) stats USING(job_id)
          WHERE NOT p.archived ORDER BY j.updated_at DESC,j.job_id""",
        )
        summary = one(cx, base + " SELECT " + COUNTS + EXTRA + " FROM cells")
        waiting, pending = review_backlog(cx)
        summary["pending_packages"] = sum(waiting.values())
        for job in jobs:
            job["pending_packages"] = waiting.get(job["job_id"], 0)
        clock = datetime.fromtimestamp(now() / 1000, LAB_ZONE)
        begin = int(
            clock.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
        )
        today = one(
            cx,
            """SELECT count(*) groups,
            coalesce(sum(r.target_count) FILTER(WHERE (SELECT count(*) FROM visible_item i WHERE i.package_id=p.package_id)=2),0) pairs,
            coalesce(sum(r.target_count) FILTER(WHERE (SELECT count(*) FROM visible_item i WHERE i.package_id=p.package_id)=1),0) packets,
            coalesce(sum(p.ended_at-p.triggered_at),0) duration_ms
            FROM visible_package p JOIN visible_run r USING(run_id) WHERE r.state='completed' AND p.ended_at>=? AND p.ended_at<?""",
            begin,
            begin + 86400000,
        )
        today.update(date=clock.date().isoformat(), zone="UTC+08:00")
        storage = storage_usage(cx)
        storage["free"] = shutil.disk_usage(store.root).free
        storage["bytes"] += storage["release_bytes"]
        inv = inventory.status(cx, store.epoch)
        active = one(
            cx,
            f"""SELECT r.run_id,r.station_id,r.state,r.target_count,l.queue_id,
            r.created_at,t.job_id,t.name task_name FROM visible_run r JOIN visible_station s USING(station_id)
            JOIN visible_task t USING(task_id) LEFT JOIN queue_attempt a USING(run_id)
            LEFT JOIN queue_line l USING(line_id) WHERE r.state IN {ACTIVE}""",
        )
        recent = rows(
            cx,
            """SELECT r.run_id,r.station_id,r.state,t.name task_name,j.name job_name,t.job_id,
            r.updated_at,p.status,p.matched,r.target_count,ps.ordinal,t.channel,json_extract(t.radio,'$.phy') phy
            FROM visible_run r JOIN visible_station s USING(station_id) JOIN visible_task t USING(task_id) JOIN visible_job j USING(job_id)
            JOIN plan_station ps ON ps.station_id=r.station_id AND ps.plan_version_id=r.plan_version_id
            LEFT JOIN visible_package p USING(run_id) ORDER BY r.updated_at DESC LIMIT 8""",
        )
        return {
            **cursor(cx, store),
            "summary": summary,
            "jobs": jobs,
            "today": today,
            "storage": storage,
            "nodes": [{"name": n["name"], "online": n["online"]} for n in inv["nodes"]],
            "boards": [
                {"name": d["alias"] or d["label"], "state": d["state"]}
                for d in inv["devices"]
            ],
            "active": active,
            "pending": pending,
            "reminder": reminder(cx, who["operator_id"]),
            "recent": recent,
        }
