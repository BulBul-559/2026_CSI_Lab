"""Read-only map for an immutable plan, with independently refreshed progress."""

import json

from fastapi import APIRouter, Query, Request

from .http import find, read
from .radio import legs
from .scenes import unpack_scene
from .store import one

router = APIRouter()


def _layout(cx, plan_id, task):
    def point_for(site_id):
        tx = find(cx, "tx_site", site_id)
        site = {k: tx[k] for k in ("tx_site_id", "code", "reference")}
        site["xyz_m"] = [tx[k] for k in "xyz"]
        return site

    site = point_for(task["tx_site_id"]) if task["tx_site_id"] else None
    layout = {}
    if task.get("kind") == "iq":
        ids = dict.fromkeys(s["bs"] for s in json.loads(task["radio"])["tx_slots"])
        layout["tx_sites"] = [point_for(key) for key in ids]
    stations = {}
    for row in cx.execute(
        """SELECT p.ordinal,p.station_id,p.required,r.role,l.location_id,
                  l.code,l.x,l.y,l.z,l.reference
           FROM plan_station p JOIN station_rx r USING(plan_version_id,station_id)
           JOIN visible_location l USING(location_id)
           WHERE p.plan_version_id=? ORDER BY p.ordinal,r.role""",
        (plan_id,),
    ):
        entry = stations.setdefault(
            row["station_id"],
            {
                "station_id": row["station_id"],
                "ordinal": row["ordinal"],
                "required": bool(row["required"]),
                "rx": [],
            },
        )
        point = {k: row[k] for k in ("location_id", "role", "code", "reference")}
        point["xyz_m"] = [row[k] for k in "xyz"]
        entry["rx"].append(point)
    scene_id = find(cx, "job", task["job_id"])["scene_version_id"]
    return {
        "scene": unpack_scene(find(cx, "scene_version", scene_id)),
        "tx": site,
        **layout,
        "stations": list(stations.values()),
    }


def _progress(cx, plan_id):
    task = find(cx, "task", find(cx, "plan_version", plan_id)["task_id"])
    expected = len(legs(json.loads(task["radio"])))
    # A repeat may temporarily change the marker, never its passed credit.
    state = {}
    required = completed = 0
    for visit in cx.execute(
        """SELECT p.ordinal,p.required,s.skip_reason,s.first_triggered_at,
                  max(r.state IN ('settling','arming','recording','draining','finalizing')) AS running,
                  count(DISTINCT r.leg) FILTER (WHERE g.status='accepted')=? AS done,
                  max(g.status='pending_review') AS pending
           FROM plan_station p JOIN visible_station s USING(station_id)
           LEFT JOIN visible_run r USING(station_id) LEFT JOIN visible_package g USING(run_id)
           WHERE p.plan_version_id=? GROUP BY p.ordinal""",
        (
            expected,
            plan_id,
        ),
    ):
        if visit["required"]:
            required += 1
            completed += int(bool(visit["done"]))
        if visit["running"]:
            status = "running"
        elif visit["done"]:
            status = "accepted"
        elif visit["pending"]:
            status = "pending"
        elif visit["skip_reason"] is not None:
            status = "skipped"
        elif visit["first_triggered_at"] is not None:
            status = "retry"
        else:
            continue
        state[visit["ordinal"]] = status
    return state, {"required": required, "completed": completed}


@router.get("/plans/{plan_id}/map")
def plan_map(request: Request, plan_id: str, after: int | None = Query(None, ge=0)):
    """First read includes geometry. Poll only the event cursor and mutable state."""
    with read(request) as (cx, _):
        plan = find(cx, "plan_version", plan_id)
        cursor = one(cx, "SELECT coalesce(max(event_id),0) AS cursor FROM event")[
            "cursor"
        ]
        if after == cursor:
            return {"cursor": cursor}
        task = find(cx, "task", plan["task_id"])
        progress, coverage = _progress(cx, plan_id)
        return {
            "cursor": cursor,
            "active": task["active_plan_version_id"] == plan_id,
            "progress": progress,
            "coverage": coverage,
            **(_layout(cx, plan_id, task) if after is None else {}),
        }
