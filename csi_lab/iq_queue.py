"""Read-only navigation across current IQ plans. No device checks or run ownership."""

from typing import Literal

from fastapi import APIRouter, Query, Request

from .http import find, read, require
from .store import rows

router = APIRouter()

Scope = Literal[
    "all", "active", "pending_review", "remaining", "rejected", "accepted", "skipped"
]

# A configuration at a station is one row, even when it has multiple rounds,
# receivers or attempts. Only the current published plan can appear here. Do
# not group by ordinal or point: the same coordinates can be visited twice.
_CURRENT = """
WITH current AS (
    SELECT ps.plan_version_id, s.station_id, s.task_id, ps.ordinal, ps.required,
           t.created_at, r.run_id, coalesce(r.state,'unstarted') AS state,
           CASE
               WHEN r.state IN ('queued','recording','stopping') THEN 'active'
               WHEN r.state='pending_review' THEN 'pending_review'
               WHEN s.skip_reason IS NOT NULL THEN 'skipped'
               WHEN r.state IN ('accepted','rejected') THEN r.state
               ELSE 'remaining'
           END AS bucket
      FROM visible_task t
      JOIN visible_plan_version pv ON pv.task_id=t.task_id
            AND pv.plan_version_id=t.active_plan_version_id AND pv.state='published'
      JOIN plan_station ps ON ps.plan_version_id=pv.plan_version_id
      JOIN visible_station s ON s.station_id=ps.station_id AND s.task_id=t.task_id
      LEFT JOIN iq_run r ON r.rowid=(
          SELECT max(i.rowid) FROM iq_run i
           WHERE i.station_id=ps.station_id AND i.plan_version_id=ps.plan_version_id
      )
     WHERE t.job_id=? AND t.kind='iq'
)
"""


@router.get("/jobs/{job_id}/queue")
def queue(
    request: Request,
    job_id: str,
    scope: Scope = "all",
    offset: int = Query(0, ge=0, le=2**31 - 1),
    limit: int = Query(12, ge=1, le=100),
):
    with read(request) as (cx, _):
        job = find(cx, "job", job_id)
        require(job["kind"] == "iq", 409, "WRONG_KIND", "请使用 IQ Job")
        scene = find(cx, "scene_version", job["scene_version_id"])
        project = find(cx, "project", scene["project_id"])
        counts = {
            r["bucket"]: r["n"]
            for r in rows(
                cx,
                _CURRENT + "SELECT bucket,count(*) n FROM current GROUP BY bucket",
                job_id,
            )
        }
        counts["all"] = sum(counts.values())
        total = counts.get(scope, 0)
        # A review or retake may remove the last row on a previously open page.
        if offset >= total:
            offset = max(0, (total - 1) // limit * limit)
        page = rows(
            cx,
            _CURRENT
            + """, page AS (
                SELECT * FROM current WHERE ?='all' OR bucket=?
                ORDER BY ordinal,created_at,task_id LIMIT ? OFFSET ?
            )
            SELECT a.*,t.name task_name,t.center_hz,
                   json_extract(t.capture,'$.rounds') AS rounds,
                   json_extract(t.radio,'$.source') AS source,
                   json_extract(t.radio,'$.data_path') AS data_path,
                   (SELECT group_concat(code, ' / ') FROM (
                        SELECT l.code FROM station_rx sr JOIN location l USING (location_id)
                        WHERE sr.station_id=a.station_id AND sr.plan_version_id=a.plan_version_id
                        ORDER BY sr.role
                   )) AS points
            FROM page a JOIN task t ON t.task_id=a.task_id
            ORDER BY a.ordinal,a.created_at,a.task_id""",
            job_id,
            scope,
            scope,
            limit,
            offset,
        )
        for item in page:
            item["required"] = bool(item["required"])
        return {
            "job_id": job_id,
            "job_name": job["name"],
            "project_name": project["name"],
            "project_id": project["project_id"],
            "scene_version_id": job["scene_version_id"],
            "counts": counts,
            "items": page,
            "offset": offset,
            "total": total,
        }
