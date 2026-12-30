"""Ordered Job layouts. Legacy scenes without an owner remain readable and editable."""

import json
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field

from .geometry import XYZ, Plan, preview
from .http import Body, Change, Label, command, find, match, read, require
from .store import digest, encode, now, rows, uid

router = APIRouter()


@dataclass(frozen=True)
class Layout:
    scene: str
    owner: str | None

    @property
    def params(self):
        return self.scene, self.owner


def layout_for(job):
    return Layout(
        job["scene_version_id"], job["job_id"] if job["independent_layout"] else None
    )


def resolve(cx, request, write=False):
    path = request.path_params
    layout = (
        layout_for(find(cx, "job", path["job_id"]))
        if "job_id" in path
        else Layout(path["scene_id"], None)
    )
    scene = find(cx, "scene_version", layout.scene)
    if write:
        project = find(cx, "project", scene["project_id"])
        require(not project["archived"], 409, "ARCHIVED", "已归档项目只读")
    return layout


def empty_scope(name):
    return encode(
        {"name": name, "tx_site_ids": [], "device_sets": [], "radio_options": []}
    )


def layout_locked(cx, layout):
    return bool(
        cx.execute(
            """SELECT 1 FROM job WHERE scene_version_id=?
        AND (CASE WHEN independent_layout THEN job_id END) IS ? AND layout_locked LIMIT 1""",
            layout.params,
        ).fetchone()
    )


def writable_points(cx, request):
    layout = resolve(cx, request, True)
    require(
        not layout_locked(cx, layout),
        409,
        "LAYOUT_LOCKED",
        "点位规划已锁定。需要修改时请新建 Job 并复制点位。",
    )
    return layout


class ConfirmLayout(Body):
    tx_hash: Label
    rx_hash: Label


@router.post("/jobs/{job_id}/lock-layout")
def lock_layout(request: Request, job_id: str, data: ConfirmLayout):
    def apply(cx, _):
        job = find(cx, "job", job_id)
        match(request, job)
        layout = writable_points(cx, request)
        listening = (
            job["kind"] == "iq" and json.loads(job["scope"])["source"] == "listen"
        )
        for table, expected in (("tx_site", data.tx_hash), ("location", data.rx_hash)):
            require(
                (listening and table == "tx_site")
                or cx.execute(
                    f"SELECT 1 FROM {table} WHERE scene_version_id=? AND job_id IS ? LIMIT 1",
                    layout.params,
                ).fetchone(),
                409,
                "NO_POINTS",
                "监听至少保存一个 UE 接收点"
                if listening
                else "至少保存一个发射点和一个接收点",
            )
            require(
                expected == layout_hash(cx, layout, table),
                409,
                "LAYOUT_CHANGED",
                "确认期间点位有变动，请刷新后重新检查",
            )
        cx.execute(
            """UPDATE job SET layout_locked=1,version=version+1,updated_at=?
            WHERE scene_version_id=? AND (CASE WHEN independent_layout THEN job_id END) IS ?""",
            (now(), *layout.params),
        )
        return Change(
            "job.layout_locked",
            job_id,
            {"job_id": job_id, "version": job["version"] + 1},
        )

    return command(request, data, apply)


def create_layout(cx, scene_id, name, source=None, *, kind="csi", iq_source=None):
    require(
        (kind == "iq" and iq_source in ("listen", "scheduled"))
        or (kind == "csi" and iq_source is None),
        422,
        "BAD_SOURCE",
        "IQ 请选择监听或主动测量，CSI 不接受 IQ 信号来源",
    )
    key = uid()
    scope = (
        encode({"name": name, "source": iq_source})
        if kind == "iq"
        else empty_scope(name)
    )
    cx.execute(
        """INSERT INTO job(job_id,scene_version_id,name,scope,created_at,updated_at,independent_layout,kind)
           VALUES(?,?,?,?,?,?,1,?)""",
        (key, scene_id, name, scope, now(), now(), kind),
    )
    if source:
        require(source.scene == scene_id, 409, "WRONG_SCENE", "只能复制本场景的点位")
        for table in ("location", "tx_site"):
            sites = cx.execute(
                f"""SELECT code,x,y,z,reference,orientation,note,sort_order FROM {table}
                    WHERE scene_version_id=? AND job_id IS ? ORDER BY sort_order""",
                source.params,
            ).fetchall()
            cx.executemany(
                f"INSERT INTO {table} VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [(uid(), scene_id, *r[:7], now(), key, r[7]) for r in sites],
            )
    return key


class NewLayout(Body):
    name: Label
    kind: Literal["csi", "iq"] = "csi"
    source: Literal["listen", "scheduled"] | None = None
    copy_job_id: Label | None = None
    copy_scene_points: bool = False


@router.post("/scenes/{scene_id}/layouts")
def add_layout(request: Request, scene_id: str, data: NewLayout):
    def apply(cx, _):
        layout = resolve(cx, request, True)
        source = None
        if data.copy_job_id:
            source = layout_for(find(cx, "job", data.copy_job_id))
        elif data.copy_scene_points:
            source = layout
        key = create_layout(
            cx, scene_id, data.name, source, kind=data.kind, iq_source=data.source
        )
        return Change(
            "job.created", key, {"job_id": key, "url": f"/api/v1/jobs/{key}"}, 201
        )

    return command(request, data, apply)


@router.post("/scenes/{scene_id}/plan-preview")
@router.post("/jobs/{job_id}/plan-preview")
def generate(request: Request, plan: Plan):
    with read(request) as (cx, _):
        resolve(cx, request)
    return preview(plan)


class Site(Body):
    code: Label
    xyz_m: XYZ
    reference: Label
    orientation: dict[str, XYZ] | None = None
    note: str = ""


class Batch(Body):
    items: list[Site] = Field(min_length=1, max_length=10000)


class Update(Site):
    id: Label


class Patch(Body):
    base_hash: Label
    updates: list[Update] = Field(default_factory=list, max_length=10000)
    delete_ids: list[Label] = Field(default_factory=list, max_length=10000)
    order_ids: list[Label] = Field(default_factory=list, max_length=10000)


def table_of(request):
    return "location" if request.url.path.endswith("/locations") else "tx_site"


def layout_hash(cx, layout, table):
    return digest(
        encode(
            [
                tuple(r)
                for r in cx.execute(
                    f"""SELECT * FROM {table} WHERE scene_version_id=? AND job_id IS ?
            ORDER BY sort_order""",
                    layout.params,
                )
            ]
        )
    )


def locked_ids(cx, layout, table):
    if table == "location":
        return {
            p[0]
            for p in cx.execute(
                """SELECT l.location_id FROM location l WHERE l.scene_version_id=? AND l.job_id IS ?
               AND EXISTS(SELECT 1 FROM station_rx r WHERE r.location_id=l.location_id)""",
                layout.params,
            )
        }
    # Task combination indices refer to the full ordered TX list, not just one site.
    ids = set()
    for row in cx.execute(
        """SELECT scope FROM job j WHERE j.kind='csi' AND j.scene_version_id=?
           AND (CASE WHEN j.independent_layout THEN j.job_id END) IS ?
           AND EXISTS (SELECT 1 FROM task t WHERE t.job_id=j.job_id)""",
        layout.params,
    ):
        ids.update(json.loads(row[0])["tx_site_ids"])
    return ids


@router.post("/scenes/{scene_id}/locations")
@router.post("/scenes/{scene_id}/tx-sites")
@router.post("/jobs/{job_id}/locations")
@router.post("/jobs/{job_id}/tx-sites")
def register_sites(request: Request, data: Site | Batch):
    table = table_of(request)
    points = data.items if isinstance(data, Batch) else [data]

    def apply(cx, _):
        layout = writable_points(cx, request)
        existing = {
            r[0]
            for r in cx.execute(
                f"SELECT code FROM {table} WHERE scene_version_id=? AND job_id IS ?",
                layout.params,
            )
        }
        start = len(existing)
        values, result = [], []
        for i, p in enumerate(points, 1):
            require(
                p.code not in existing,
                409,
                "DUPLICATE_CODE",
                "点位编号已存在",
                point_code=p.code,
                row=i,
            )
            existing.add(p.code)
            key = uid()
            values.append(
                (
                    key,
                    layout.scene,
                    p.code,
                    *p.xyz_m,
                    p.reference,
                    encode(p.orientation) if p.orientation else None,
                    p.note,
                    now(),
                    layout.owner,
                    start + i,
                )
            )
            result.append({table + "_id": key, "code": p.code})
        require(
            len(existing) <= 10000, 422, "LIMIT_EXCEEDED", "当前布局同类点位超过一万"
        )
        cx.executemany(f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", values)
        return Change(
            table + ".created",
            layout.owner or layout.scene,
            {"items": result, "url": request.url.path},
            201,
        )

    return command(request, data, apply)


def adjust_tx_scope(cx, layout, order):
    # No task yet: preserve the user's subset of transmitters in the new order.
    for j in rows(
        cx,
        """SELECT * FROM job j WHERE j.kind='csi' AND scene_version_id=?
                AND (CASE WHEN independent_layout THEN job_id END) IS ?
                AND NOT EXISTS (SELECT 1 FROM task t WHERE t.job_id=j.job_id)""",
        *layout.params,
    ):
        config = json.loads(j["scope"])
        previous = config["tx_site_ids"]
        selected = set(previous)
        new_ids = [k for k in order if k in selected]
        if previous == new_ids:
            continue
        indices = {k: str(i) for i, k in enumerate(new_ids)}

        def remap(code, previous=previous, indices=indices):
            pos, tail = code.split(".", 1)
            idx = indices.get(previous[int(pos)])
            return None if idx is None else f"{idx}.{tail}"

        config["tx_site_ids"] = new_ids
        config["required_combinations"] = [
            v for k in config.get("required_combinations", []) if (v := remap(k))
        ]
        config["exceptions"] = {
            v: reason
            for k, reason in config.get("exceptions", {}).items()
            if (v := remap(k))
        }
        cx.execute(
            "UPDATE job SET scope=?,version=version+1,updated_at=? WHERE job_id=?",
            (encode(config), now(), j["job_id"]),
        )


@router.patch("/scenes/{scene_id}/locations")
@router.patch("/scenes/{scene_id}/tx-sites")
@router.patch("/jobs/{job_id}/locations")
@router.patch("/jobs/{job_id}/tx-sites")
def patch_sites(request: Request, data: Patch):
    table = table_of(request)
    key = table + "_id"

    def apply(cx, _):
        layout = writable_points(cx, request)
        require(
            data.base_hash == layout_hash(cx, layout, table),
            409,
            "LAYOUT_CHANGED",
            "点位已更改，请刷新后重试",
        )
        existing = {
            r[0]: r[1]
            for r in cx.execute(
                f"SELECT {key},code FROM {table} WHERE scene_version_id=? AND job_id IS ? ORDER BY sort_order",
                layout.params,
            )
        }
        edits = {p.id: p for p in data.updates}
        deleted = set(data.delete_ids)
        require(
            len(edits) == len(data.updates)
            and len(deleted) == len(data.delete_ids)
            and not deleted.intersection(edits)
            and (deleted | edits.keys()) <= existing.keys(),
            422,
            "BAD_SITE",
            "点位重复或不属于当前布局",
        )
        locked = locked_ids(cx, layout, table)
        require(
            not locked.intersection(deleted | edits.keys()),
            409,
            "IN_USE",
            "点位已用于计划，请新建 Job 并复制点位后修改",
        )
        order = data.order_ids or [k for k in existing if k not in deleted]
        require(
            len(order) == len(existing) - len(deleted)
            and set(order) == existing.keys() - deleted,
            422,
            "BAD_ORDER",
            "顺序须恰好包含保留的全部点位",
        )
        codes = {edits[k].code if k in edits else existing[k] for k in order}
        require(
            len(codes) == len(order),
            409,
            "DUPLICATE_CODE",
            "编号冲突，请调整前缀或起始编号",
        )
        cx.executemany(f"DELETE FROM {table} WHERE {key}=?", [(k,) for k in deleted])
        # Move all changing names out of the way first so A↔B is atomic.
        cx.executemany(
            f"UPDATE {table} SET code=? WHERE {key}=?", [(uid(), k) for k in edits]
        )
        cx.executemany(
            f"""UPDATE {table} SET code=?,x=?,y=?,z=?,reference=?,
                    note=coalesce(?,note),orientation=CASE WHEN ? THEN ? ELSE orientation END
                    WHERE {key}=?""",
            [
                (
                    p.code,
                    *p.xyz_m,
                    p.reference,
                    p.note if "note" in p.model_fields_set else None,
                    "orientation" in p.model_fields_set,
                    encode(p.orientation) if p.orientation is not None else None,
                    p.id,
                )
                for p in edits.values()
            ],
        )
        if data.order_ids or deleted:
            cx.executemany(
                f"UPDATE {table} SET sort_order=? WHERE {key}=?", enumerate(order, 1)
            )
            if table == "tx_site":
                adjust_tx_scope(cx, layout, order)
        return Change(
            table + ".edited",
            layout.owner or layout.scene,
            {
                "updated": len(edits),
                "deleted": len(deleted),
                "layout_hash": layout_hash(cx, layout, table),
            },
        )

    return command(request, data, apply)


@router.get("/scenes/{scene_id}/locations")
@router.get("/scenes/{scene_id}/tx-sites")
@router.get("/jobs/{job_id}/locations")
@router.get("/jobs/{job_id}/tx-sites")
def list_sites(
    request: Request,
    cursor: str = Query("", pattern=r"^[0-9]{0,10}$"),
    limit: int = Query(50, ge=1, le=200),
    min_z: float | None = None,
    max_z: float | None = None,
    all_jobs: bool = False,
):
    table = table_of(request)
    cursor = int(cursor or 0)
    key = table + "_id"
    with read(request) as (cx, _):
        layout = resolve(cx, request)
        full = all_jobs and "scene_id" in request.path_params
        where = "scene_version_id=?" if full else "scene_version_id=? AND job_id IS ?"
        args = (layout.scene,) if full else layout.params
        items = rows(
            cx,
            f"""SELECT * FROM visible_{table} WHERE {where}
                     AND (? IS NULL OR z>=?) AND (? IS NULL OR z<=?)
                     ORDER BY job_id,sort_order LIMIT ? OFFSET ?""",
            *args,
            min_z,
            min_z,
            max_z,
            max_z,
            limit + 1,
            cursor,
        )
        meta = {}
        if not cursor and not full:
            meta["layout_hash"] = layout_hash(cx, layout, table)
        frozen = not full and layout_locked(cx, layout)
        locked = locked_ids(cx, layout, table) if not full and not frozen else set()
    for item in items:
        item["xyz_m"] = [item.pop(axis) for axis in "xyz"]
        item["locked"] = frozen or item[key] in locked
        if item["orientation"]:
            item["orientation"] = json.loads(item["orientation"])
    return {
        **meta,
        "items": items[:limit],
        "next_cursor": str(cursor + limit) if len(items) > limit else None,
        "has_more": len(items) > limit,
    }
