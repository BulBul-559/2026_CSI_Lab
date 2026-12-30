"""Browsable collection hierarchy, descriptive edits and confirmed removals."""

import json
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field

from .http import Body, Change, Label, command, find, match, read, require
from .store import encode, now, rows

router = APIRouter(prefix="/manage")
Kind = Literal["projects", "jobs", "tasks", "packages", "items"]
LEVELS = ("projects", "jobs", "tasks", "packages", "items")
ALIASES = ("p", "j", "t", "g", "i")
JOINS = (
    "visible_project p",
    "JOIN visible_scene_version v ON v.project_id=p.project_id JOIN visible_job j USING(scene_version_id)",
    "JOIN visible_task t USING(job_id) LEFT JOIN visible_tx_site x ON x.tx_site_id=t.tx_site_id",
    """JOIN visible_station s ON s.task_id=t.task_id JOIN visible_run r ON r.station_id=s.station_id
       JOIN plan_station ps ON ps.station_id=r.station_id AND ps.plan_version_id=r.plan_version_id
       JOIN visible_package g ON g.run_id=r.run_id""",
    "JOIN visible_item i ON i.package_id=g.package_id JOIN visible_location l ON l.location_id=i.location_id JOIN device d ON d.device_id=i.device_id",
)
FIELDS = (
    "p.project_id, p.name project_name",
    "j.job_id,j.name job_name,j.scene_version_id,v.revision_no scene_revision",
    "t.task_id,t.kind signal_kind,t.name task_name,t.channel,t.mode_id,x.code tx_code,t.tx_site_id",
    "r.station_id,r.leg,substr(r.leg,1,2) direction,r.target_count,r.plan_version_id,ps.ordinal, (SELECT revision_no FROM plan_version pv WHERE pv.plan_version_id=r.plan_version_id) plan_revision,g.package_id,g.status,g.matched,g.triggered_at",
    "l.code location_code,d.label device_label",
)
ITEM_ANNOTATIONS = """(SELECT group_concat(a.display_name||' · '||a.note,' | ' ORDER BY a.annotation_id)
 FROM annotation a WHERE a.package_id=g.package_id AND (a.role IS NULL OR a.role=i.role))"""
SEARCH = (
    ("p.project_id", "p.name", "p.place", "p.owner", "p.description", "p.note"),
    ("j.job_id", "j.name", "j.scene_version_id"),
    ("t.task_id", "t.name", "x.tx_site_id", "x.code"),
    (
        "g.package_id",
        "g.note",
        "ps.ordinal",
        "r.station_id",
        "r.plan_version_id",
        "r.run_id",
        "r.session_id",
    ),
    (
        "i.item_id",
        "i.note",
        "i.role",
        "i.location_id",
        "l.code",
        "d.device_id",
        "d.label",
        "d.alias",
        ITEM_ANNOTATIONS,
    ),
)


def text_filter(kind, term):
    """Search the current level and its parents with the same fields in both views."""
    term = term.strip()
    if not term:
        return "1", []
    columns = [col for group in SEARCH[: LEVELS.index(kind) + 1] for col in group]
    sql = " OR ".join(f"instr(lower({col}),lower(?))" for col in columns)
    return "(" + sql + ")", [term] * len(columns)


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
    joins = "scene_version v2 JOIN visible_job j2 USING(scene_version_id)"
    fields = ""
    if level == 0:
        fields += f", (SELECT count(*) FROM {joins} WHERE {root}) job_count"
    joins += " JOIN visible_task t2 USING(job_id)"
    if level < 2:
        fields += f", (SELECT count(*) FROM {joins} WHERE {root}) task_count"
    joins += " JOIN visible_station USING(task_id) JOIN visible_run USING(station_id) JOIN visible_package USING(run_id)"
    return (
        fields
        + f""", (SELECT count(*) FROM {joins} WHERE {root}) package_count,
        (SELECT count(*) FROM {joins} JOIN visible_item USING(package_id) WHERE {root}) item_count"""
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
    clause, params = text_filter(kind, q)
    filters = [clause]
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
    source += " WHERE " + " AND ".join(filters)
    with read(request) as (cx, _):
        total = cx.execute(f"SELECT count(*) FROM {source}", params).fetchone()[0]
        items = rows(
            cx,
            f"""SELECT {ALIASES[level]}.*, {key} id, {columns}{counts(level)},
                  (SELECT reason FROM data_protection WHERE kind='{("package" if level == 4 else kind[:-1])}' AND entity_id={("g.package_id" if level == 4 else key)}) protected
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
