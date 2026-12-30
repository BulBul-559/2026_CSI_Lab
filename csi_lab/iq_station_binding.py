"""Compare a mounted research package with a current, exportable IQ station.

A match says nothing about who acquired the file or where antennas were
actually placed. No decoder credentials, RF or station progress are involved.
"""

from . import iq_schedule, iq_visits, plans
from .http import Problem
from .store import encode, one

# The station importer only accepts the second priority layout. Keep this
# contract independent of optional build and bench tooling on a deployed Hub.
STATION_TAIL = (
    7552,
    6784,
    6080,
    5440,
    4864,
    4288,
    3776,
    3264,
    3072,
    2368,
    2048,
    1600,
    1408,
    960,
    640,
    256,
)
_REASONS = {
    "matched": "研究包与当前可导出的站次计划一致。未核验实测位置或采集来源。",
    "unlinked": "文件未附带已发布站次的台架计划。",
    "changed": "原站次当前不可导出，请核对计划版本、点位和设备绑定。",
    "mismatch": "研究包与已发布站次的计划、设备或时序不一致。",
}
_INVALID = (KeyError, ValueError, TypeError, AttributeError, IndexError, OverflowError)


def _check(condition):
    if not condition:
        raise ValueError("STATION_MISMATCH")


def _check_bench(manifest):
    plan = manifest["plan"]
    document = iq_schedule.BenchDocument.model_validate(plan["published"])
    document.match(plan)
    _check(
        encode(document.model_dump()) == encode(plan["published"])
        and not set(plan).difference(
            {
                "tx",
                "rx",
                "rate_hz",
                "center_hz",
                "delay_us",
                "schedule_us",
                "rx_lead_us",
                "anchor_pairs",
                "tx_model",
                "rx_models",
                "tx_origin",
                "trace_tail",
                "published",
                "tx_latency",
                "first_anomaly",
                "no_announce",
                "retained_bench",
            }
        )
        and all(type(t) is int for t in plan["trace_tail"])
        and tuple(plan["trace_tail"]) == STATION_TAIL
        and manifest["reviews"] == []
    )
    return document


def inspect_file(path, sha256):
    from .signal import iq_replay

    # Inspect only the in-memory snapshot that passed the full replay validator.
    try:
        manifest, _ = iq_replay.verified_local_package(path, expected_sha256=sha256)
    except iq_replay.DualTimingMismatch:
        return "mismatch", None
    if (
        manifest["source"] != "iq-anchor-dual-bench"
        or "published" not in manifest["plan"]
    ):
        return "unlinked", None
    try:
        return "matched", _check_bench(manifest)
    except _INVALID:
        return "mismatch", None


def _response(status, station=None):
    return {
        "status": status,
        "reason": _REASONS[status],
        "matched": status == "matched",
        "research_only": True,
        "updates_progress": False,
        "station": station,
    }


def resolve(cx, status, document):
    if document is None:
        return _response(status)
    s = document.station
    # Labels, IDs and station details returned to the browser must come only
    # from the visible Hub hierarchy. A file cannot supply new display names.
    info = one(
        cx,
        """SELECT p.project_id,p.name project_name,j.job_id,j.name job_name,
                   t.task_id,t.name task_name,pv.plan_version_id,pv.revision_no plan_revision,
                   s.station_id,ps.ordinal
              FROM visible_plan_version pv
              JOIN visible_task t ON t.task_id=pv.task_id AND t.kind='iq'
              JOIN visible_station s ON s.task_id=t.task_id
              JOIN plan_station ps ON ps.station_id=s.station_id AND ps.plan_version_id=pv.plan_version_id
              JOIN visible_job j ON j.job_id=t.job_id
              JOIN visible_scene_version sv ON sv.scene_version_id=j.scene_version_id
              JOIN visible_project p ON p.project_id=sv.project_id
             WHERE pv.plan_version_id=? AND s.station_id=?""",
        s.plan_version_id,
        s.station_id,
    )
    if not info:
        return _response("changed")
    try:
        inputs, plan_hash = iq_visits.plan_inputs(cx, s.plan_version_id)
        (station,) = plans.station_rows(cx, s.plan_version_id, station_id=s.station_id)
        current = iq_schedule._compile(
            cx, inputs, plan_hash, s.plan_version_id, station
        )
    except Problem as exc:
        if exc.status not in (404, 409):
            raise
        return _response("changed")
    except _INVALID:
        return _response("changed")
    if encode(current.document()) != encode(document.model_dump()):
        return _response("mismatch")
    return _response(
        "matched",
        {
            **info,
            "bs": current.tx.code,
            "receivers": [{"role": r.role, "code": r.code} for r in current.rx],
            "required": current.required,
        },
    )
