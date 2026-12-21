"""Browsable collection hierarchy, descriptive edits and confirmed removals."""

import hmac
import json
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field

from . import removal
from .http import Body, Change, Label, command, csrf, find, match, read, require
from .store import encode, now, rows

router = APIRouter(prefix="/manage")
Kind = Literal["projects", "jobs", "tasks", "packages", "items"]
LEVELS = ("projects", "jobs", "tasks", "packages", "items")
ALIASES = ("p", "j", "t", "g", "i")
JOINS = (
    "project p",
    "JOIN scene_version v ON v.project_id=p.project_id JOIN job j USING(scene_version_id)",
    "JOIN task t USING(job_id) JOIN tx_site x ON x.tx_site_id=t.tx_site_id",
    """JOIN station s ON s.task_id=t.task_id JOIN run r ON r.station_id=s.station_id
       JOIN plan_station ps ON ps.station_id=r.station_id AND ps.plan_version_id=r.plan_version_id
       JOIN package g ON g.run_id=r.run_id""",
    "JOIN item i ON i.package_id=g.package_id JOIN location l ON l.location_id=i.location_id JOIN device d ON d.device_id=i.device_id",
)
FIELDS = (
    "p.project_id, p.name project_name",
    "j.job_id,j.name job_name,j.scene_version_id,v.revision_no scene_revision",
    "t.task_id,t.name task_name,t.channel,t.mode_id,x.code tx_code,t.tx_site_id",
    "r.station_id,r.target_count,r.plan_version_id,ps.ordinal,g.package_id,g.status,g.matched,g.triggered_at",
    "l.code location_code,d.label device_label",
)
SEARCH = (
    ("p.name", "p.place", "p.owner", "p.description", "p.note"),
    ("j.name",),
    ("t.name", "x.code"),
    ("g.note", "g.package_id", "ps.ordinal"),
    ("i.note", "l.code", "d.label", "i.role"),
)


def unpack(row):
    for field in (
        "scope",
        "radio",
        "capture",
        "quality_policy",
        "install",
        "placement",
    ):
        if field in row:
            row[field] = json.loads(row[field])
    return row


def counts(level):
    if level > 2:
        return ""
    root = ["v2.project_id=p.project_id", "j2.job_id=j.job_id", "t2.task_id=t.task_id"][
        level
    ]
    joins = "scene_version v2 JOIN job j2 USING(scene_version_id)"
    fields = ""
    if level == 0:
        fields += f", (SELECT count(*) FROM {joins} WHERE {root}) job_count"
    joins += " JOIN task t2 USING(job_id)"
    if level < 2:
        fields += f", (SELECT count(*) FROM {joins} WHERE {root}) task_count"
    joins += " JOIN station USING(task_id) JOIN run USING(station_id) JOIN package USING(run_id)"
    return (
        fields
        + f""", (SELECT count(*) FROM {joins} WHERE {root}) package_count,
        (SELECT count(*) FROM {joins} JOIN item USING(package_id) WHERE {root}) item_count"""
    )


@router.get("/{kind}")
def browse(
    request: Request,
    kind: Kind,
    project_id: str = "",
    scene_version_id: str = "",
    job_id: str = "",
    task_id: str = "",
    package_id: str = "",
    status: str = "",
    q: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    level = LEVELS.index(kind)
    key = f"{ALIASES[level]}.{kind[:-1]}_id"
    columns = ",".join(FIELDS[: level + 1])
    source = " ".join(JOINS[: level + 1])
    filters = ["1"]
    params = []
    for minimum, col, value in (
        (0, "p.project_id", project_id),
        (1, "j.scene_version_id", scene_version_id),
        (1, "j.job_id", job_id),
        (2, "t.task_id", task_id),
        (3, "g.package_id", package_id),
        (3, "g.status", status),
    ):
        if value:
            require(level >= minimum, 422, "BAD_FILTER", "筛选字段不适用于当前层级")
            filters.append(f"{col}=?")
            params.append(value)
    if q.strip():
        search = [key, *(col for group in SEARCH[: level + 1] for col in group)]
        filters.append(
            "(" + " OR ".join(f"instr(lower({col}),lower(?))" for col in search) + ")"
        )
        params.extend([q.strip()] * len(search))
    source += " WHERE " + " AND ".join(filters)
    with read(request) as (cx, _):
        total = cx.execute(f"SELECT count(*) FROM {source}", params).fetchone()[0]
        items = rows(
            cx,
            f"""SELECT {ALIASES[level]}.*, {key} id, {columns}{counts(level)}
                  FROM {source} ORDER BY {key} DESC LIMIT ? OFFSET ?""",
            *params,
            limit,
            offset,
        )
    return {"total": total, "items": [unpack(row) for row in items]}


class Edit(Body):
    name: Label | None = None
    note: str | None = Field(None, max_length=4000)


@router.patch("/{kind}/{key}")
def edit(
    request: Request,
    kind: Literal["jobs", "tasks", "packages", "items"],
    key: str,
    data: Edit,
):
    def apply(cx, _):
        table = kind[:-1]
        row = find(cx, table, key)
        match(request, row)
        level = LEVELS.index(kind)
        owner = cx.execute(
            f"""SELECT p.archived FROM {" ".join(JOINS[: level + 1])}
              WHERE {ALIASES[level]}.{table}_id=?""",
            (key,),
        ).fetchone()
        require(not owner["archived"], 409, "ARCHIVED", "请先恢复项目")
        if kind in ("jobs", "tasks"):
            require(data.name and data.note is None, 422, "BAD_INPUT", "请填写名称")
            if kind == "jobs":
                scope = {**json.loads(row["scope"]), "name": data.name}
                cx.execute(
                    "UPDATE job SET name=?,scope=?,version=version+1,updated_at=? WHERE job_id=?",
                    (data.name, encode(scope), now(), key),
                )
            else:
                cx.execute(
                    "UPDATE task SET name=?,version=version+1,updated_at=? WHERE task_id=?",
                    (data.name, now(), key),
                )
        else:
            require(
                data.note is not None and data.name is None,
                422,
                "BAD_INPUT",
                "请提交备注字段",
            )
            pkg = row if kind == "packages" else find(cx, "package", row["package_id"])
            require(
                pkg["status"] != "collecting", 409, "NOT_SEALED", "录制完成后可编辑备注"
            )
            cx.execute(
                f"UPDATE {table} SET note=?,version=version+1 WHERE {table}_id=?",
                (data.note.strip(), key),
            )
        return Change(f"{table}.changed", key, unpack(find(cx, table, key)))

    return command(request, data, apply)


def confirmed(request, who, plan):
    return csrf(request, encode([who["client_id"], who["operator_id"], plan.signature]))


@router.get("/{kind}/{key}/impact")
def inspect(request: Request, kind: Kind, key: str):
    with read(request) as (cx, who):
        plan = removal.Plan(cx, kind, key)
        return {**plan.summary, "token": confirmed(request, who, plan)}


class Confirm(Body):
    token: Label


@router.delete("/{kind}/{key}")
def delete(request: Request, kind: Kind, key: str, data: Confirm):
    def apply(cx, who):
        plan = removal.Plan(cx, kind, key)
        require(not plan.blocked, 409, "IN_USE", plan.blocked)
        require(
            hmac.compare_digest(
                data.token.encode(), confirmed(request, who, plan).encode()
            ),
            409,
            "IMPACT_CHANGED",
            "数据或删除范围已改变，请重新核对并确认",
        )
        plan.execute(cx)
        return Change(kind[:-1] + ".deleted", key, plan.summary)

    result = command(request, data, apply)
    removal.cleanup(request.app.state.store, request.app.state.library)
    return result
