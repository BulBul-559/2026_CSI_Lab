"""Append-only field notes and reproducible quality evaluations of a sealed group."""

import json

from fastapi import APIRouter, Request
from pydantic import Field

from . import analysis, processing
from .geometry import XYZ
from .http import Body, Change, Label, command, find, match, read, require
from .store import encode, now, one, rows, uid

router = APIRouter()


class Annotation(Body):
    prior_annotation_id: Label | None = None
    role: Label | None = None
    xyz_m: XYZ | None = None
    note: Label


def notes(cx, key):
    result = rows(
        cx, "SELECT * FROM annotation WHERE package_id=? ORDER BY annotation_id", key
    )
    for r in result:
        if r["xyz_m"]:
            r["xyz_m"] = json.loads(r["xyz_m"])
    return result


@router.get("/packages/{key}/annotations")
def annotations(request: Request, key: str):
    with read(request) as (cx, _):
        p = find(cx, "package", key)
        return {"items": notes(cx, key), "version": p["version"]}


@router.post("/packages/{key}/annotations")
def append(request: Request, key: str, data: Annotation):
    def save(cx, who):
        p = find(cx, "package", key)
        match(request, p)
        require(p["manifest_asset_id"], 409, "NOT_SEALED", "请等待封存")
        prior = one(
            cx,
            "SELECT annotation_id FROM annotation WHERE package_id=? ORDER BY annotation_id DESC LIMIT 1",
            key,
        )
        require(
            (prior and prior["annotation_id"]) == data.prior_annotation_id,
            409,
            "NOTE_CHANGED",
            "现场标注已变化，请重新核对",
        )
        if data.role:
            require(
                data.role == "tx"
                or one(
                    cx,
                    "SELECT 1 FROM item WHERE package_id=? AND role=?",
                    key,
                    data.role,
                ),
                422,
                "BAD_ROLE",
                "未找到对应角色",
            )
        require(
            data.xyz_m is None or data.role, 422, "BAD_ROLE", "坐标更正需要指定角色"
        )
        aid = uid()
        cx.execute(
            "INSERT INTO annotation VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                aid,
                key,
                data.prior_annotation_id,
                data.role,
                encode(data.xyz_m) if data.xyz_m else None,
                data.note,
                who["operator_id"],
                who["client_id"],
                who["display_name"],
                now(),
            ),
        )
        cx.execute("UPDATE package SET version=version+1 WHERE package_id=?", (key,))
        return Change(
            "package.annotated",
            key,
            {"annotation_id": aid, "version": p["version"] + 1},
        )

    return command(request, data, save)


class Evaluate(Body):
    first: int = Field(default=1, ge=1)
    last: int | None = Field(default=None, ge=1)
    reference: int | None = Field(default=None, ge=1)
    algorithm: Label = processing.VERSION


@router.post("/packages/{key}/quality")
def evaluate(request: Request, key: str, data: Evaluate):
    require(
        data.algorithm == processing.VERSION, 422, "BAD_VERSION", "不支持该质检规则"
    )
    with read(request) as (cx, _):
        p, manifest, index, lanes = analysis.source(request.app.state.store, cx, key)
        sha = find(cx, "asset", p["manifest_asset_id"])["sha256"]
    events = [e for e in index["events"] if e["window_no"]]
    last = data.last or len(events)
    ref = data.reference or (data.first + last) // 2
    require(
        data.first <= ref <= last <= len(events),
        422,
        "BAD_WINDOW",
        "参考包和窗口须在正式片段内",
    )
    cfg = json.loads(manifest["session"]["config"])
    reports = []
    for item in manifest["items"]:
        r = item["role"]
        frames = [lanes[r][e["source_index"][r]] for e in events[data.first - 1 : last]]
        end = json.loads(item["summary"] or "null")
        profile = processing.metrics(
            frames,
            cfg,
            ref - data.first,
            first=data.first,
            end=end,
            target=p["target_count"],
        )
        profile.update(
            first=data.first,
            last=last,
            reference=ref,
            excluded=len(index["excluded"][r]),
            end=end,
        )
        reports.append(
            (uid(), item["item_id"], sha, processing.VERSION, now(), encode(profile))
        )

    def save(cx, who):
        current = find(cx, "package", key)
        match(request, current)
        require(
            current["manifest_asset_id"] == p["manifest_asset_id"],
            409,
            "SOURCE_CHANGED",
            "请重新加载原片段",
        )
        wid = uid()
        cx.execute(
            "INSERT INTO work(work_id,state,kind,total,completed,created_at,updated_at) VALUES(?,'ready','quality',?,?,?,?)",
            (wid, len(reports), len(reports), now(), now()),
        )
        cx.executemany("INSERT INTO quality VALUES(?,?,?,?,?,?)", reports)
        cx.executemany(
            "INSERT INTO quality_work VALUES(?,?)", [(wid, q[0]) for q in reports]
        )
        return Change(
            "quality.evaluated",
            key,
            {
                "work_id": wid,
                "quality_ids": [q[0] for q in reports],
                "version": current["version"],
            },
        )

    return command(request, data, save)
