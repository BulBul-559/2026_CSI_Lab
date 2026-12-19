import json
from pathlib import Path

from fastapi import APIRouter, Form, Query, Request, Response, UploadFile
from pydantic import Field

from . import objects
from .geometry import XYZ, FrameOfReference, Plan, Registration, preview, validate_model
from .http import Body, Change, Label, command, find, match, read, require
from .store import encode, now, one, rows, uid

router = APIRouter()


class Upload(Body):
    purpose: Label
    name: Label
    sha256: str


@router.post("/assets")
def upload(request: Request, file: UploadFile, purpose: str = Form("model")):
    require(purpose == "model", 415, "FORMAT_UNSUPPORTED", "当前入口支持场景模型")
    name = Path((file.filename or "").replace(chr(92), "/")).name
    require(0 < len(name) <= 160, 422, "BAD_INPUT", "模型文件名无效")
    with read(request):
        pass
    limit = 64 * 1024 * 1024
    data = file.file.read(limit + 1)
    require(len(data) <= limit, 413, "LIMIT_EXCEEDED", "模型不能超过 64 MiB")
    media = validate_model(data, Path(name).suffix.lower())
    obj = objects.install(request.app.state.store, data, media)

    def apply(cx, who):
        key = objects.register(cx, obj, "client", who["client_id"], purpose, name)
        return Change(
            "asset.created",
            key,
            {
                "asset_id": key,
                "sha256": obj.sha256,
                "size_bytes": obj.size,
                "media_type": media,
                "name": name,
                "url": f"/api/v1/assets/{key}/content",
            },
            201,
        )

    return command(
        request, Upload(purpose=purpose, name=name, sha256=obj.sha256), apply
    )


def model(cx, who, key):
    record = one(
        cx,
        """SELECT a.* FROM asset a JOIN asset_usage u USING(asset_id)
            WHERE asset_id=? AND purpose='model' AND
            (owner_type='scene_version' OR (owner_type='client' AND owner_id=?))""",
        key,
        who["client_id"],
    )
    require(record, 404, "NOT_FOUND", "未找到模型")
    return record


@router.get("/assets/{key}/content")
def content(request: Request, key: str):
    with read(request) as (cx, who):
        record = model(cx, who, key)
    data = objects.load(request.app.state.store, record)
    return Response(
        data,
        media_type=record["media_type"],
        headers={"ETag": '"' + record["sha256"] + '"'},
    )


class Scene(Body):
    description: Label
    model_asset_id: Label | None = None
    frame: FrameOfReference
    registration: Registration | None = None
    conditions: dict[str, str] = Field(default_factory=dict)


def unpack_scene(scene):
    return {
        **scene,
        **{
            key: json.loads(scene[key]) if scene[key] else None
            for key in ("frame", "registration", "conditions")
        },
    }


def active(cx, key):
    project = find(cx, "project", key)
    require(not project["archived"], 409, "ARCHIVED", "已归档项目只读")
    return project


@router.post("/projects/{project_id}/scenes")
def create_scene(request: Request, project_id: str, data: Scene):
    require(
        data.model_asset_id or not data.registration,
        422,
        "BAD_INPUT",
        "无模型不能提交配准",
    )
    registration = data.registration.checked() if data.registration else None

    def apply(cx, who):
        project = active(cx, project_id)
        match(request, project)
        key = uid()
        revision = one(
            cx,
            "SELECT COALESCE(max(revision_no),0)+1 next FROM scene_version WHERE project_id=?",
            project_id,
        )["next"]
        if data.model_asset_id:
            model(cx, who, data.model_asset_id)
            cx.execute(
                "INSERT INTO asset_usage VALUES (?,'scene_version',?,'model','')",
                (data.model_asset_id, key),
            )
        cx.execute(
            "INSERT INTO scene_version VALUES(?,?,?,?,?,?,?,?,?)",
            (
                key,
                project_id,
                revision,
                data.model_asset_id,
                data.description,
                encode(data.frame.model_dump()),
                encode(registration) if registration else None,
                encode(data.conditions),
                now(),
            ),
        )
        cx.execute(
            "UPDATE project SET version=version+1,updated_at=? WHERE project_id=?",
            (now(), project_id),
        )
        return Change(
            "scene.created",
            key,
            {
                **unpack_scene(find(cx, "scene_version", key)),
                "project_version": project["version"] + 1,
                "url": f"/api/v1/scenes/{key}",
            },
            201,
        )

    return command(request, data, apply)


@router.get("/projects/{project_id}/scenes")
def scenes(request: Request, project_id: str):
    with read(request) as (cx, _):
        find(cx, "project", project_id)
        values = rows(
            cx,
            "SELECT * FROM scene_version WHERE project_id=? ORDER BY revision_no DESC",
            project_id,
        )
        return {"items": [unpack_scene(v) for v in values]}


@router.get("/scenes/{scene_id}")
def detail(request: Request, scene_id: str):
    with read(request) as (cx, _):
        return unpack_scene(find(cx, "scene_version", scene_id))


@router.post("/scenes/{scene_id}/plan-preview")
def generate(request: Request, scene_id: str, plan: Plan):
    with read(request) as (cx, _):
        find(cx, "scene_version", scene_id)
    return preview(plan)


class Site(Body):
    code: Label
    xyz_m: XYZ
    reference: Label
    orientation: dict[str, XYZ] | None = None
    note: str = ""


class Batch(Body):
    items: list[Site] = Field(min_length=1, max_length=10000)


def register_sites(request, scene_id, data, table):
    points = data.items if isinstance(data, Batch) else [data]

    def apply(cx, _):
        scene = find(cx, "scene_version", scene_id)
        active(cx, scene["project_id"])
        existing = {
            r[0]
            for r in cx.execute(
                f"SELECT code FROM {table} WHERE scene_version_id=?", (scene_id,)
            )
        }
        values = []
        result = []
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
                    scene_id,
                    p.code,
                    *p.xyz_m,
                    p.reference,
                    encode(p.orientation) if p.orientation else None,
                    p.note,
                    now(),
                )
            )
            result.append({table + "_id": key, "code": p.code})
        require(
            table != "location" or len(existing) <= 10000,
            422,
            "LIMIT_EXCEEDED",
            "本场景目标点超过一万",
        )
        cx.executemany(f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?,?,?)", values)
        return Change(
            table + ".created",
            scene_id,
            {"items": result, "url": request.url.path},
            201,
        )

    return command(request, data, apply)


@router.post("/scenes/{scene_id}/locations")
def register_rx(request: Request, scene_id: str, data: Site | Batch):
    return register_sites(request, scene_id, data, "location")


@router.post("/scenes/{scene_id}/tx-sites")
def register_tx(request: Request, scene_id: str, data: Site | Batch):
    return register_sites(request, scene_id, data, "tx_site")


@router.get("/scenes/{scene_id}/locations")
@router.get("/scenes/{scene_id}/tx-sites")
def list_sites(
    request: Request,
    scene_id: str,
    cursor: str = "",
    limit: int = Query(50, ge=1, le=200),
    min_z: float | None = None,
    max_z: float | None = None,
):
    table = "location" if request.url.path.endswith("/locations") else "tx_site"
    key = table + "_id"
    with read(request) as (cx, _):
        find(cx, "scene_version", scene_id)
        items = rows(
            cx,
            f"""SELECT * FROM {table} WHERE scene_version_id=? AND {key}>?
                    AND (? IS NULL OR z>=?) AND (? IS NULL OR z<=?) ORDER BY {key} LIMIT ?""",
            scene_id,
            cursor,
            min_z,
            min_z,
            max_z,
            max_z,
            limit + 1,
        )
    for item in items:
        item["xyz_m"] = [item.pop(axis) for axis in "xyz"]
        if item["orientation"]:
            item["orientation"] = json.loads(item["orientation"])
    return {
        "items": items[:limit],
        "next_cursor": items[limit - 1][key] if len(items) > limit else None,
        "has_more": len(items) > limit,
    }
