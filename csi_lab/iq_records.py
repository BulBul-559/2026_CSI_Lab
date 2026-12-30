"""Read-only IQ catalog. List and filter without opening any archived asset."""

from typing import Literal

from fastapi import APIRouter, Query, Request

from .http import read
from .store import rows

router = APIRouter(prefix="/iq")
Status = Literal[
    "",
    "queued",
    "recording",
    "stopping",
    "pending_review",
    "accepted",
    "rejected",
    "incomplete",
    "interrupted",
]

_SOURCE = """iq_run r
  JOIN visible_station s ON s.station_id=r.station_id
  JOIN visible_task t ON t.task_id=s.task_id AND t.kind='iq'
  JOIN visible_plan_version pv ON pv.plan_version_id=r.plan_version_id AND pv.task_id=t.task_id
  JOIN visible_job j ON j.job_id=t.job_id
  JOIN visible_scene_version v ON v.scene_version_id=j.scene_version_id
  JOIN visible_project p ON p.project_id=v.project_id"""


def _options(cx, project_id, job_id):
    """Show available ancestors even when the selected status has no matches."""
    result = {}
    terms = ["1"]
    args = []
    for name, column, label, parent in (
        ("projects", "p.project_id", "p.name", project_id),
        ("jobs", "j.job_id", "j.name", job_id),
        ("tasks", "t.task_id", "t.name", None),
    ):
        result[name] = rows(
            cx,
            f"""SELECT DISTINCT {column} id,{label} name FROM {_SOURCE}
              WHERE {" AND ".join(terms)} ORDER BY name,id""",
            *args,
        )
        if parent:
            terms.append(f"{column}=?")
            args.append(parent)
    return result


@router.get("/records")
def records(
    request: Request,
    project_id: str = "",
    job_id: str = "",
    task_id: str = "",
    status: Status = "",
    q: str = Query(default="", max_length=160),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=200),
):
    terms = ["1"]
    args = []
    for column, value in (
        ("p.project_id", project_id),
        ("j.job_id", job_id),
        ("t.task_id", task_id),
        ("r.state", status),
    ):
        if value:
            terms.append(f"{column}=?")
            args.append(value)
    if q.strip():
        fields = (
            "r.run_id",
            "r.package_id",
            "p.name",
            "j.name",
            "t.name",
            "a.note",
            "json_extract(r.snapshot,'$.device_name')",
            "json_extract(r.snapshot,'$.bridge_device_name')",
            "json_extract(r.snapshot,'$.station.rx[0].code')",
            "json_extract(r.snapshot,'$.station.rx[1].code')",
            "json_extract(r.snapshot,'$.tx.device_name')",
        )
        terms.append(
            "(" + " OR ".join(f"instr(lower({k}),lower(?))" for k in fields) + ")"
        )
        args.extend([q.strip()] * len(fields))
    source = f"""{_SOURCE} LEFT JOIN iq_review a ON a.run_id=r.run_id
       LEFT JOIN operator reviewer ON reviewer.operator_id=a.operator_id
       WHERE {" AND ".join(terms)}"""
    with read(request) as (cx, _):
        total = cx.execute(f"SELECT count(*) FROM {source}", args).fetchone()[0]
        page = rows(
            cx,
            f"""SELECT r.run_id,r.package_id,r.state,r.created_at,r.updated_at,
                  r.station_id,r.rounds,p.project_id,p.name project_name,j.job_id,j.name job_name,
                  t.task_id,t.name task_name,t.center_hz,pv.revision_no plan_revision,
                  json_extract(r.snapshot,'$.station.ordinal') ordinal,
                  json_extract(r.snapshot,'$.station.rx[0].code')
                      ||coalesce(' / '||json_extract(r.snapshot,'$.station.rx[1].code'),'') location_code,
                  json_extract(r.snapshot,'$.tx.device_name') tx_device_name,
                  json_extract(r.snapshot,'$.device_name') device_name,
                  json_extract(r.snapshot,'$.bridge_device_name') bridge_device_name,
                  json_extract(r.snapshot,'$.preflight.readout') readout,
                  json_extract(r.snapshot,'$.preflight.profile') profile,
                  json_extract(r.snapshot,'$.preflight.order_verified') order_verified,
                  reviewer.display_name reviewer_name,
                  CASE WHEN json_extract(r.snapshot,'$.preflight.readout')='anchor' THEN
                    CASE WHEN r.state IN ('pending_review','rejected','accepted')
                            AND json_extract(r.recovery,'$.recovery')='confirmed'
                            AND (SELECT count(*) FROM iq_segment sg WHERE sg.run_id=r.run_id
                                 AND sg.lane IN (1,2) AND sg.round_no=1 AND sg.error IS NULL)=2
                        THEN 1 ELSE 0 END
                  ELSE (SELECT count(*) FROM iq_segment sg
                      WHERE sg.run_id=r.run_id AND sg.error IS NULL
                      AND (json_extract(r.snapshot,'$.preflight.readout') IS NOT 'iqb1'
                           OR (json_extract(r.recovery,'$.iqb1['||(sg.round_no-1)||'].released')=1
                               AND json_extract(r.recovery,'$.iqb1['||(sg.round_no-1)||'].identity_confirmed')=1
                               AND json_extract(r.recovery,'$.iqb1['||(sg.round_no-1)||'].segment_id')=sg.segment_id))
                      AND (json_extract(r.snapshot,'$.preflight.readout') IS NOT 'iqw1'
                           OR (r.state IN ('pending_review','accepted','rejected')
                               AND json_extract(r.recovery,'$.recovery')='confirmed'
                               AND json_extract(r.recovery,'$.iqw1[0].released')=1
                               AND json_extract(r.recovery,'$.iqw1[0].identity_confirmed')=1))) END valid_rounds
             FROM {source} ORDER BY r.created_at DESC,r.rowid DESC LIMIT ? OFFSET ?""",
            *args,
            limit,
            offset,
        )
        for item in page:
            item["order_verified"] = bool(item["order_verified"])
        return {
            "total": total,
            "items": page,
            "filters": _options(cx, project_id, job_id),
        }
