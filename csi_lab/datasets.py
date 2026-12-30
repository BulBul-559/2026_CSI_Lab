"""Plan-scoped data selection, independent review revisions and frozen exports."""

import json
import shutil
from typing import Literal

from fastapi import APIRouter, Query, Request

from . import analysis, hdf
from . import matrix as mx
from .http import Body, Change, Label, command, find, match, read, require
from .store import digest, encode, now, one, rows, uid

router = APIRouter()


def inventory(cx, key):
    d = mx.definition(cx, key)
    base = mx.scope(cx, mx.Scope(**d["spec"]))
    return d, base, mx.candidates(cx, base)


def recycled_picks(cx, key):
    return one(
        cx,
        """SELECT count(*) n FROM selection s JOIN hidden h
        ON h.kind='package' AND h.entity_id=s.package_id WHERE s.dataset_id=?""",
        key,
    )["n"]


def snapshot(cx, key, choice=None):
    d, base, options = inventory(cx, key)
    if choice is None:
        require(
            not recycled_picks(cx, key),
            409,
            "SOURCE_RECYCLED",
            "有选样记录位于回收站，请恢复或重新选样",
        )
    selected = mx.saved(cx, key) if choice is None else mx.pick(base, options, choice)
    snap = mx.build(base, options, selected)
    snap.update(
        dataset_id=key,
        version=d["version"],
        template_digest=hdf.template_digest(d["spec"], snap),
    )
    return d, snap, selected, digest(encode(snap))


def summary(snap):
    return {
        "version": snap["version"],
        "selected": snap["selected"],
        "covered": snap["covered"],
        "required": snap["required"],
        "missing_cells": len(snap["missing_cells"]),
        "missing_stations": len(snap["missing_stations"]),
        "estimated_bytes": snap["estimated_bytes"],
        "groups": [
            {
                "group_id": gid,
                "config": g["config"],
                "shape": g["shape"],
                "axes": g["axes"],
                "scene_axes": mx.scene_axes(g["axes"]),
                "count": len(g["cells"]),
            }
            for gid, g in snap["groups"].items()
        ],
    }


@router.get("/datasets")
def datasets(request: Request, scene_version_id: str):
    with read(request) as (cx, _):
        return {
            "items": rows(
                cx,
                "SELECT dataset_id,name,version,updated_at FROM visible_dataset WHERE scene_version_id=? ORDER BY updated_at DESC",
                scene_version_id,
            )
        }


@router.post("/datasets")
def create(request: Request, data: mx.Scope):
    def apply(cx, who):
        mx.scope(cx, data)
        key = uid()
        cx.execute(
            """INSERT INTO dataset(dataset_id,scene_version_id,name,spec,operator_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)""",
            (
                key,
                data.scene_version_id,
                data.name,
                encode(data.model_dump()),
                who["operator_id"],
                now(),
                now(),
            ),
        )
        return Change("dataset.created", key, mx.definition(cx, key), 201)

    return command(request, data, apply)


@router.get("/datasets/{key}")
def detail(request: Request, key: str):
    with read(request) as (cx, _):
        return mx.definition(cx, key)


@router.patch("/datasets/{key}")
def change(request: Request, key: str, data: mx.Scope):
    def apply(cx, _):
        d = mx.definition(cx, key)
        match(request, d)
        require(
            d["scene_version_id"] == data.scene_version_id,
            409,
            "SCENE_CHANGED",
            "另一个场景请新建草稿",
        )
        base = mx.scope(cx, data)
        picks = mx.saved(cx, key)
        # A restored selection must still belong to this draft's scope.
        if picks or recycled_picks(cx, key):
            require(
                all(
                    d["spec"][f] == getattr(data, f)
                    for f in (
                        "target_role",
                        "roles",
                        "plan_version_ids",
                        "location_ids",
                    )
                ),
                409,
                "SELECTION_EXISTS",
                "请先清空选择，或另建草稿",
            )
        if picks:
            mx.build(base, mx.candidates(cx, base), picks)
        cx.execute(
            "UPDATE dataset SET name=?,spec=?,version=version+1,updated_at=? WHERE dataset_id=?",
            (data.name, encode(data.model_dump()), now(), key),
        )
        return Change("dataset.changed", key, mx.definition(cx, key))

    return command(request, data, apply)


@router.get("/datasets/{key}/candidates")
def candidates(
    request: Request,
    key: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    excluded: bool = False,
    location_id: str | None = None,
    tx_site_id: str | None = None,
    task_id: str | None = None,
):
    with read(request) as (cx, _):
        d, _, options = inventory(cx, key)
        saved = mx.saved(cx, key)
    page = [
        {
            **v,
            "round_no": saved[k][1] if k in saved else None,
            "stale": k in saved and saved[k][0] != v["review_id"],
        }
        for k, v in options.items()
        if (excluded or v["status"] == "accepted")
        and (not location_id or location_id == v["location_id"])
        and (not tx_site_id or tx_site_id == v["tx_site_id"])
        and (not task_id or task_id == v["task_id"])
    ]
    return {
        "items": page[cursor : cursor + limit],
        "total": len(page),
        "version": d["version"],
        "next_cursor": cursor + limit if cursor + limit < len(page) else None,
    }


@router.get("/datasets/{key}/selection")
def selected(request: Request, key: str):
    with read(request) as (cx, _):
        d = mx.definition(cx, key)
        return {
            "version": d["version"],
            "rounds": {pid: n for pid, (_, n) in mx.saved(cx, key).items()},
        }


@router.post("/datasets/{key}/selection-preview")
def preview_selection(request: Request, key: str, data: mx.Choose):
    with read(request) as (cx, _):
        _, snap, picks, sha = snapshot(cx, key, data)
        prev = mx.saved(cx, key)
        hidden = recycled_picks(cx, key)
    return {
        **summary(snap),
        "preview_hash": sha,
        "added": len(picks.items() - prev.items()),
        "removed": len(prev.items() - picks.items()) + hidden,
    }


@router.put("/datasets/{key}/selection")
def select(request: Request, key: str, data: mx.Choose):
    def apply(cx, _):
        d, snap, picks, sha = snapshot(cx, key, data)
        match(request, d)
        require(
            sha == data.preview_hash,
            409,
            "PREVIEW_CHANGED",
            "候选记录已变更，请重新预览",
        )
        cx.execute("DELETE FROM selection WHERE dataset_id=?", (key,))
        cx.executemany(
            "INSERT INTO selection VALUES(?,?,?,?)",
            ((key, pid, review, n) for pid, (review, n) in picks.items()),
        )
        cx.execute(
            "UPDATE dataset SET version=version+1,updated_at=? WHERE dataset_id=?",
            (now(), key),
        )
        return Change(
            "dataset.selected", key, {**summary(snap), "version": d["version"] + 1}
        )

    return command(request, data, apply)


@router.get("/datasets/{key}/matrix")
def matrix(
    request: Request,
    key: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    with read(request) as (cx, _):
        _, snap, _, _ = snapshot(cx, key)
    return {
        **summary(snap),
        "items": [c for g in snap["groups"].values() for c in g["cells"]][
            cursor : cursor + limit
        ],
        "station_gaps": [
            {"station_id": i, **snap["stations"][i]}
            for i in snap["missing_stations"][cursor : cursor + limit]
        ],
        "cell_gaps": snap["missing_cells"][cursor : cursor + limit],
    }


class Cell(Body):
    package_id: Label
    version: int


@router.post("/datasets/{key}/preview")
def preview(request: Request, key: str, data: Cell):
    with read(request) as (cx, _):
        d, snap, picks, _ = snapshot(cx, key)
    require(
        data.package_id in picks and data.version == d["version"],
        409,
        "SELECTION_CHANGED",
        "选择或草稿已变更",
    )
    cell = next(
        c
        for g in snap["groups"].values()
        for c in g["cells"]
        if c["package_id"] == data.package_id
    )
    return analysis.preview(
        request,
        data.package_id,
        analysis.Preview(**d["spec"]["recipe"], roles=cell["roles"]),
    )


def space(store, snap):
    return shutil.disk_usage(store.root).free >= snap["estimated_bytes"] + 16777216


@router.post("/datasets/{key}/validate")
def validate(request: Request, key: str):
    store = request.app.state.store
    with read(request) as (cx, _):
        _, snap, _, sha = snapshot(cx, key)
    require(snap["selected"], 422, "EMPTY", "请先选择通过审核的记录")
    require(space(store, snap), 409, "NO_SPACE", "发布目录剩余空间不足")
    for g in snap["groups"].values():
        for cell in g["cells"]:
            hdf.extract(store, g, cell, snap["spec"])
    return {**summary(snap), "validation_hash": sha, "blockers": []}


class Publish(Body):
    validation_hash: Label
    completeness: Literal["complete", "partial"] = "complete"
    note: str = ""


def info(cx, key):
    r = one(
        cx,
        """SELECT release_id, work_id, dataset_id, revision_no, dataset_version,
             validation_hash, completeness, note, operator_id, created_at, size_bytes, sha256
             FROM release WHERE release_id=?""",
        key,
    )
    require(r, 404, "NOT_FOUND", "找不到此发布版本")
    return {**r, **find(cx, "work", r["work_id"])}


@router.post("/datasets/{key}/releases")
def publish(request: Request, key: str, data: Publish):
    def apply(cx, who):
        d, snap, _, sha = snapshot(cx, key)
        match(request, d)
        require(
            sha == data.validation_hash and snap["selected"],
            409,
            "VALIDATION_CHANGED",
            "请重新验证草稿",
        )
        require(
            space(request.app.state.store, snap),
            409,
            "NO_SPACE",
            "发布目录剩余空间不足",
        )
        if data.completeness == "complete":
            require(
                not snap["missing_cells"] and not snap["missing_stations"],
                409,
                "COVERAGE_GAP",
                "存在未覆盖站次或缺测单元",
            )
        else:
            require(data.note.strip(), 422, "MISSING_REASON", "请说明部分发布的原因")
        existing = one(
            cx,
            "SELECT release_id FROM release JOIN work USING(work_id) WHERE dataset_id=? AND validation_hash=? AND completeness=? AND note=? AND state IN ('queued','running','ready')",
            key,
            sha,
            data.completeness,
            data.note,
        )
        if existing:
            rid = existing["release_id"]
        else:
            rid, wid = uid(), uid()
            revision = one(
                cx,
                "SELECT coalesce(max(revision_no),0)+1 n FROM release WHERE dataset_id=?",
                key,
            )["n"]
            cx.execute(
                "INSERT INTO work(work_id,state,kind,total,created_at,updated_at) VALUES(?,'queued','publish',?,?,?)",
                (wid, snap["selected"], now(), now()),
            )
            cx.execute(
                """INSERT INTO release(release_id,work_id,dataset_id,revision_no,dataset_version,validation_hash,completeness,note,snapshot,operator_id,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    rid,
                    wid,
                    key,
                    revision,
                    d["version"],
                    sha,
                    data.completeness,
                    data.note,
                    encode(snap),
                    who["operator_id"],
                    now(),
                ),
            )
        return Change("release.requested", rid, info(cx, rid), 202)

    return command(request, data, apply)


@router.get("/datasets/{key}/releases")
def releases(request: Request, key: str):
    with read(request) as (cx, _):
        return {
            "items": [
                info(cx, r[0])
                for r in cx.execute(
                    "SELECT release_id FROM visible_release WHERE dataset_id=? ORDER BY revision_no DESC",
                    (key,),
                )
            ]
        }


@router.get("/releases/{key}")
def release(request: Request, key: str):
    with read(request) as (cx, _):
        r = info(cx, key)
        snap = json.loads(find(cx, "release", key)["snapshot"])
        reviews = dict(
            cx.execute("SELECT package_id,review_id FROM review ORDER BY revision_no")
        )
        notes = dict(
            cx.execute(
                "SELECT package_id,max(annotation_id) FROM annotation GROUP BY package_id"
            )
        )
        r["changed_annotations"] = [
            c["package_id"]
            for g in snap["groups"].values()
            for c in g["cells"]
            if notes.get(c["package_id"]) != c.get("annotation_id")
        ]
        r["changed_reviews"] = [
            c["package_id"]
            for g in snap["groups"].values()
            for c in g["cells"]
            if reviews.get(c["package_id"]) != c["review_id"]
        ]
        return r


@router.get("/releases/{key}/sources")
def sources(
    request: Request,
    key: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    with read(request) as (cx, _):
        snap = json.loads(find(cx, "release", key)["snapshot"])
    cells = [c for g in snap["groups"].values() for c in g["cells"]]
    return {
        "items": cells[cursor : cursor + limit],
        "total": len(cells),
        "spec": snap["spec"],
    }


@router.get("/works")
def works(request: Request):
    with read(request) as (cx, _):
        return {"items": rows(cx, "SELECT * FROM work ORDER BY work_id DESC LIMIT 100")}


@router.get("/works/{key}")
def work(request: Request, key: str):
    with read(request) as (cx, _):
        return find(cx, "work", key)


class Cancel(Body):
    reason: Label


@router.post("/works/{key}/cancel")
def cancel(request: Request, key: str, data: Cancel):
    def apply(cx, _):
        w = find(cx, "work", key)
        match(request, w)
        require(w["state"] in ("queued", "running"), 409, "WORK_DONE", "作业已结束")
        cx.execute(
            "UPDATE work SET cancel=1,error=?,version=version+1 WHERE work_id=?",
            (data.reason, key),
        )
        return Change("work.cancelling", key, find(cx, "work", key))

    return command(request, data, apply)
