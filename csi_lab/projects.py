from fastapi import APIRouter, Query, Request

from .http import Body, Change, Label, command, find, match, read, require, response
from .store import now, rows, uid

router = APIRouter()


class Project(Body):
    name: Label
    place: Label
    owner: Label
    description: str = ""
    note: str = ""


class Edit(Body):
    name: Label | None = None
    place: Label | None = None
    owner: Label | None = None
    description: str | None = None
    note: str | None = None
    archived: bool | None = None


def insert_project(cx, data):
    key = uid()
    cx.execute(
        """INSERT INTO project(project_id,name,place,owner,description,note,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
        (
            key,
            data.name,
            data.place,
            data.owner,
            data.description,
            data.note,
            now(),
            now(),
        ),
    )
    return key


@router.post("/projects")
def create(request: Request, data: Project):
    def apply(cx, _):
        key = insert_project(cx, data)
        return Change(
            "project.created", key, {**find(cx, "project", key), "id": key}, 201
        )

    return command(request, data, apply)


@router.get("/projects")
def projects(
    request: Request,
    archived: bool = False,
    q: str = "",
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    with read(request) as (cx, _):
        items = rows(
            cx,
            """SELECT * FROM visible_project WHERE archived=? AND project_id<?
                   AND (instr(name,?) OR instr(place,?)) ORDER BY project_id DESC LIMIT ?""",
            int(archived),
            cursor or "z",
            q,
            q,
            limit + 1,
        )
        return {
            "items": items[:limit],
            "has_more": len(items) > limit,
            "next_cursor": items[limit - 1]["project_id"]
            if len(items) > limit
            else None,
        }


@router.get("/projects/{key}")
def detail(request: Request, key: str):
    with read(request) as (cx, _):
        return response(request, find(cx, "project", key))


@router.patch("/projects/{key}")
def update(request: Request, key: str, data: Edit):
    def apply(cx, _):
        old = find(cx, "project", key)
        match(request, old)
        fields = data.model_dump(exclude_unset=True)
        require(
            fields and None not in fields.values(), 422, "BAD_INPUT", "修改字段不能为空"
        )
        require(
            not old["archived"] or fields == {"archived": False},
            409,
            "ARCHIVED",
            "请先恢复项目",
        )
        sets = ",".join(f"{name}=?" for name in fields)
        cx.execute(
            f"UPDATE project SET {sets},updated_at=?,version=version+1 WHERE project_id=?",
            (*fields.values(), now(), key),
        )
        return Change("project.changed", key, find(cx, "project", key))

    return command(request, data, apply)
