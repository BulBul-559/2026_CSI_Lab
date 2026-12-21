"""Readback of sealed packets and append-only whole-package decisions."""

import json
from typing import Literal

from fastapi import APIRouter, Query, Request

from .archive import chunks, read_lane
from .frames import unpack, window_continuity
from .http import Body, Change, Label, Problem, command, find, match, read, require
from .objects import load
from .store import encode, now, one, rows, uid

router = APIRouter()


class Decision(Body):
    decision: Literal["accepted", "rejected"]
    reason: str = ""
    prior_review_id: Label | None = None
    evidence: dict[Label, Label]
    quality_ids: dict[Label, Label] | None = None


def item_info(cx, key):
    result = find(cx, "item", key)
    result["placement"] = json.loads(result["placement"])
    return result


def package_info(cx, key):
    result = find(cx, "package", key)
    run = find(cx, "run", result["run_id"])
    result.update(
        {
            f: run[f]
            for f in (
                "station_id",
                "target_count",
                "plan_version_id",
                "reason",
                "failure",
                "operator_id",
            )
        }
    )
    result["leg"] = run["leg"]
    result["direction"] = run["leg"][:2]
    result["items"] = [
        item_info(cx, i[0])
        for i in cx.execute(
            "SELECT item_id FROM visible_item WHERE package_id=? ORDER BY role", (key,)
        )
    ]
    return result


@router.get("/packages/{key}")
def package(request: Request, key: str):
    with read(request) as (cx, _):
        return package_info(cx, key)


@router.get("/packages")
def packages(
    request: Request,
    station_id: str | None = None,
    status: str | None = None,
    before: str | None = None,
    plan_version_id: str | None = None,
    operator_id: str | None = None,
    device_id: str | None = None,
):
    with read(request) as (cx, _):
        result = rows(
            cx,
            """SELECT p.*,r.leg,substr(r.leg,1,2) direction,r.target_count,r.station_id,r.plan_version_id,r.operator_id FROM visible_package p JOIN visible_run r USING(run_id)
            WHERE (? IS NULL OR station_id=?) AND (? IS NULL OR status=?) AND (? IS NULL OR package_id<?)
            AND (? IS NULL OR plan_version_id=?) AND (? IS NULL OR operator_id=?)
            AND (? IS NULL OR EXISTS(SELECT 1 FROM visible_item i WHERE i.package_id=p.package_id AND i.device_id=?))
            ORDER BY package_id DESC LIMIT 51""",
            station_id,
            station_id,
            status,
            status,
            before,
            before,
            plan_version_id,
            plan_version_id,
            operator_id,
            operator_id,
            device_id,
            device_id,
        )
        return {
            "items": result[:50],
            "next_cursor": result[49]["package_id"] if len(result) > 50 else None,
        }


@router.get("/locations/{key}/items")
def history(
    request: Request,
    key: str,
    before: str | None = None,
    role: str | None = None,
    status: str | None = None,
    task_id: str | None = None,
):
    with read(request) as (cx, _):
        result = rows(
            cx,
            """SELECT i.item_id,i.role,i.package_id,p.status,r.station_id,r.session_id,s.task_id,p.triggered_at
        FROM visible_item i JOIN visible_package p USING(package_id) JOIN visible_run r USING(run_id) JOIN session s USING(session_id)
        WHERE i.location_id=? AND (? IS NULL OR role=?) AND (? IS NULL OR status=?) AND (? IS NULL OR item_id<?)
        AND (? IS NULL OR task_id=?) ORDER BY item_id DESC LIMIT 51""",
            key,
            role,
            role,
            status,
            status,
            before,
            before,
            task_id,
            task_id,
        )
        return {
            "items": result[:50],
            "next_cursor": result[49]["item_id"] if len(result) > 50 else None,
        }


@router.get("/items/{key}")
def item(request: Request, key: str):
    with read(request) as (cx, _):
        return item_info(cx, key)


def index_for(store, cx, key):
    pid = find(cx, "package", key)
    require(pid["index_asset_id"], 409, "NOT_SEALED", "尚未封存")
    return json.loads(load(store, find(cx, "asset", pid["index_asset_id"])))


@router.get("/packages/{key}/events")
def events(
    request: Request,
    key: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
):
    with read(request) as (cx, _):
        index = index_for(request.app.state.store, cx, key)
    events = index["events"]
    return {
        "items": events[cursor : cursor + limit],
        "matched": index["matched"],
        "sequence_gaps": index["sequence_gaps"],
        "next_cursor": cursor + limit if cursor + limit < len(events) else None,
    }


@router.get("/items/{key}/frames")
def frames(
    request: Request,
    key: str,
    scope: Literal["received", "valid", "selected"] = "received",
    cursor: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    store = request.app.state.store
    with read(request) as (cx, _):
        lane = item_info(cx, key)
        index = index_for(store, cx, lane["package_id"])
        blocks = chunks(cx, key)
    role = lane["role"]
    valid = {
        e["source_index"][role]: e
        for e in index["events"]
        if e["source_index"][role] is not None
    }
    invalid = {e["source_index"]: e["reason"] for e in index["excluded"][role]}
    ids = (
        range(lane["record_count"])
        if scope == "received"
        else [i for i, e in valid.items() if scope == "valid" or e["window_no"]]
    )
    page = ids[cursor : cursor + limit]
    wanted = set(page)
    data = {}
    for b in blocks:
        if any(
            b["source_index"] <= i < b["source_index"] + b["record_count"]
            for i in wanted
        ):
            for f in unpack(load(store, b)):
                i = f.source_index
                if i in wanted:
                    data[i] = {
                        "source_index": i,
                        "wire": f.wire(),
                        "arrival_mono_us": f.arrival_mono_us,
                        "reason": invalid.get(i),
                        "event": valid.get(i),
                    }
    return {
        "items": [data[i] for i in page],
        "total": len(ids),
        "next_cursor": cursor + limit if cursor + limit < len(ids) else None,
    }


@router.get("/packages/{key}/quality")
def quality(request: Request, key: str, history: bool = False):
    with read(request) as (cx, _):
        pkg = package_info(cx, key)
        index = index_for(request.app.state.store, cx, key)
        reports = rows(
            cx,
            """SELECT q.*,i.role FROM visible_item i JOIN visible_quality q USING(item_id)
          WHERE i.package_id=? ORDER BY q.quality_id DESC""",
            key,
        )
        if not history:
            reports = list({r["item_id"]: r for r in reversed(reports)}.values())
        for r in reports:
            r["metrics"] = json.loads(r["metrics"])
        return {
            "items": reports,
            "sequence_gaps": index["sequence_gaps"],
            "window_continuity": window_continuity(index),
            "matched": pkg["matched"],
            "selected": index["selected"],
        }


@router.get("/packages/{key}/reviews")
def reviews(request: Request, key: str):
    with read(request) as (cx, _):
        items = rows(
            cx, "SELECT * FROM review WHERE package_id=? ORDER BY revision_no", key
        )
        for review in items:
            review["evidence"] = json.loads(review["evidence"])
            review["quality_ids"] = dict(
                cx.execute(
                    "SELECT item_id,quality_id FROM review_quality WHERE review_id=?",
                    (review["review_id"],),
                )
            )
        return {"items": items}


def verify_package(cx, store, key):
    pkg = package_info(cx, key)
    require(pkg["manifest_asset_id"], 409, "NOT_SEALED", "尚未封存")
    try:
        load(store, find(cx, "asset", pkg["manifest_asset_id"]))
        index_for(store, cx, key)
        for item in pkg["items"]:
            require(
                len(read_lane(store, chunks(cx, item["item_id"])))
                == item["record_count"],
                409,
                "CORRUPT",
                "归档计数不符",
            )
    except (ValueError, OSError) as exc:
        raise Problem(409, "CORRUPT", "原始档案校验失败，无法通过审核") from exc


def decide(cx, who, key, data, pkg):
    require(
        pkg["status"] in ("pending_review", "accepted", "rejected"),
        409,
        "NOT_REVIEWABLE",
        "只有完整封存的组可复核",
    )
    prior = one(
        cx,
        "SELECT * FROM review WHERE package_id=? ORDER BY revision_no DESC LIMIT 1",
        key,
    )
    require(
        (prior and prior["review_id"]) == data.prior_review_id,
        409,
        "REVIEW_CHANGED",
        "请引用最新审核记录",
    )
    require(
        data.reason.strip() or (not prior and data.decision == "accepted"),
        422,
        "MISSING_REASON",
        "拒收和修订须说明原因",
    )
    require(
        {i["item_id"] for i in pkg["items"]} == set(data.evidence),
        422,
        "BAD_EVIDENCE",
        "请为组内每路提供判断依据",
    )
    rid = uid()
    cx.execute(
        "INSERT INTO review VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            rid,
            key,
            prior["revision_no"] + 1 if prior else 1,
            data.prior_review_id,
            who["operator_id"],
            who["client_id"],
            data.decision,
            data.reason,
            encode(data.evidence),
            now(),
        ),
    )
    quality_ids = dict(
        cx.execute(
            """SELECT q.item_id,q.quality_id FROM visible_quality q JOIN visible_item i USING(item_id)
    WHERE i.package_id=? ORDER BY q.quality_id""",
            (key,),
        )
    )
    require(
        data.quality_ids is None or quality_ids == data.quality_ids,
        409,
        "QUALITY_CHANGED",
        "请刷新核对质检结果",
    )
    for item_id, qid in quality_ids.items():
        cx.execute("INSERT INTO review_quality VALUES(?,?,?)", (rid, item_id, qid))
    cx.execute(
        "UPDATE station SET version=version+1,updated_at=? WHERE station_id=?",
        (now(), pkg["station_id"]),
    )
    cx.execute(
        "UPDATE package SET status=?,version=version+1 WHERE package_id=?",
        (data.decision, key),
    )
    return Change("package.reviewed", key, {"review_id": rid, **package_info(cx, key)})


@router.post("/packages/{key}/reviews")
def review(request: Request, key: str, data: Decision):
    if data.decision == "accepted":
        store = request.app.state.store
        with read(request) as (cx, _):
            verify_package(cx, store, key)

    def apply(cx, who):
        pkg = package_info(cx, key)
        match(request, pkg)
        from . import joint

        owning = one(
            cx,
            """SELECT q.* FROM visible_queue q JOIN queue_line l USING(queue_id)
            JOIN queue_attempt a USING(line_id) JOIN visible_package p USING(run_id)
            WHERE p.package_id=? AND q.owner IS NOT NULL""",
            key,
        )
        require(
            not owning
            or (
                owning["state"] == "review"
                and owning["client_id"] == who["client_id"]
                and owning["actor"] == who["operator_id"]
            ),
            409,
            "QUEUE_BUSY",
            "请在持有执行权的终端复核本站",
        )
        result = decide(cx, who, key, data, pkg)
        queued = joint.reviewed(cx, key, data.decision)
        if queued:
            joint.after_review(cx, queued)
        return result

    return command(request, data, apply)
