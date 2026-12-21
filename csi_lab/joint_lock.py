"""Reservation shared by independent capture, queue handover and board trials."""

import json

from .http import require
from .store import now, one


def holder(cx):
    return one(cx, "SELECT queue_id FROM visible_queue WHERE owner IS NOT NULL")


def guard(cx, queue_id=None):
    lock = holder(cx)
    require(
        (lock and lock["queue_id"]) == queue_id,
        409,
        "QUEUE_BUSY",
        "联合采集正在执行或已失去执行权",
    )


def association(cx, session):
    return one(
        cx,
        """SELECT a.*,l.visit_id,l.station_id,l.plan_version_id,l.task_id,l.queue_id,
        q.active_visit,q.owner,q.stop_requested,q.lease_until,q.scope
        FROM queue_attempt a JOIN queue_line l USING(line_id) JOIN visible_queue q USING(queue_id)
        WHERE a.session_id=?""",
        session,
    )


def allow(cx, session, station, plan, pending, attempt_id):
    assoc = association(cx, session)
    if not assoc and not attempt_id:
        guard(cx)
    else:
        require(
            assoc
            and assoc["attempt_id"] == attempt_id
            and assoc["ended_at"] is None
            and assoc["station_id"] == station
            and assoc["plan_version_id"] == plan
            and assoc["active_visit"] == assoc["visit_id"]
            and assoc["owner"]
            and not assoc["stop_requested"]
            and assoc["lease_until"] > now(),
            409,
            "QUEUE_CHANGED",
            "到位确认或队列执行权已失效",
        )
        if pending and json.loads(assoc["scope"])["review"] == "visit":
            # Only complete, earlier attempts in this very same visit.
            other = one(
                cx,
                """SELECT 1 FROM visible_package p JOIN visible_run r USING(run_id)
                LEFT JOIN queue_attempt a USING(run_id)
                LEFT JOIN queue_line l USING(line_id)
                WHERE p.status='pending_review' AND (l.visit_id IS NOT ? OR l.line_id=?
                OR r.state!='completed' OR p.manifest_asset_id IS NULL OR p.index_asset_id IS NULL
                OR a.ended_at IS NULL OR a.failure IS NOT NULL OR l.state!='review')""",
                assoc["visit_id"],
                assoc["line_id"],
            )
            if not other:
                return
    require(not pending, 409, "REVIEW_REQUIRED", "请先复核上一组", packages=pending)
