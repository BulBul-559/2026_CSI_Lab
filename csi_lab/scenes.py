import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Form, Request, Response, UploadFile
from pydantic import Field

from . import objects
from .geometry import FrameOfReference, Registration, validate_model
from .http import Body, Change, Label, command, find, match, read, require
from .layouts import create_layout
from .layouts import router as layout_router
from .projects import Project, insert_project
from .store import encode, now, one, rows, uid

router = APIRouter()
router.include_router(layout_router)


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
    first_job: Label | None = None
    first_job_kind: Literal["csi", "iq"] = "csi"
    first_job_source: Literal["listen", "scheduled"] | None = None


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


def validate_scene(data):
    require(
        data.model_asset_id or not data.registration,
        422,
        "BAD_INPUT",
        "无模型不能提交配准",
    )
    return data.registration.checked() if data.registration else None


def insert_scene(cx, who, project_id, data, registration):
    project = active(cx, project_id)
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
            "INSERT OR IGNORE INTO asset_usage VALUES (?,'project',?,'model','')",
            (data.model_asset_id, project_id),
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
    if data.first_job:
        create_layout(
            cx,
            key,
            data.first_job,
            kind=data.first_job_kind,
            iq_source=data.first_job_source,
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


class ProjectSetup(Body):
    project: Project
    scene: Scene


@router.post("/projects/initialize")
def initialize(request: Request, data: ProjectSetup):
    registration = validate_scene(data.scene)

    def apply(cx, who):
        key = insert_project(cx, data.project)
        scene = data.scene.model_copy(
            update={"first_job": data.scene.first_job or "Job 01"}
        )
        insert_scene(cx, who, key, scene, registration)
        return Change("project.created", key, find(cx, "project", key), 201)

    return command(request, data, apply)


@router.post("/projects/{project_id}/scenes")
def create_scene(request: Request, project_id: str, data: Scene):
    registration = validate_scene(data)

    def apply(cx, who):
        match(request, active(cx, project_id))
        return insert_scene(cx, who, project_id, data, registration)

    return command(request, data, apply)


@router.get("/projects/{project_id}/scenes")
def scenes(request: Request, project_id: str):
    with read(request) as (cx, _):
        find(cx, "project", project_id)
        values = rows(
            cx,
            "SELECT * FROM visible_scene_version WHERE project_id=? ORDER BY revision_no DESC",
            project_id,
        )
        return {"items": [unpack_scene(v) for v in values]}


@router.get("/scenes/{scene_id}")
def detail(request: Request, scene_id: str):
    with read(request) as (cx, _):
        return unpack_scene(find(cx, "scene_version", scene_id))
