"""Isolated Node ASGI endpoint and browser-side node directory."""

import json
import secrets
from typing import Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import archive
from .frames import MAX_BYTES
from .http import Body, Change, Label, Problem, command, find, match, read, require
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter()
wire = APIRouter(prefix="/node/v1")
LEASE = 6000


class Pair(Body):
    name: Label
    code: Label
    protocol: Literal[1]


class Board(Body):
    firmware_id: int = Field(ge=0, le=2)
    hardware_id: Label
    port: Label
    path: Literal["usb", "ethernet"] = "usb"
    cache_capacity: int | None = Field(default=None, ge=0)
    firmware: str = ""


class Instance(Body):
    node_id: Label
    node_instance_id: Label


class Hello(Instance):
    protocol: Literal[1]
    driver: Label
    devices: list[Board] = Field(max_length=3)


class Ping(Instance):
    hub_epoch: Label
    last_command_no: int = Field(ge=0)
    session_id: Label | None = None
    generation: int | None = None
    telemetry: dict = Field(default_factory=dict)


class Revoke(Body):
    reason: Label
    interrupt: bool = False


def member(cx, node_id):
    return one(
        cx,
        """SELECT s.session_id,s.generation,s.state FROM session s JOIN session_device d USING(session_id)
     WHERE node_id=? AND s.state IN ('configuring','ready','stopping') LIMIT 1""",
        node_id,
    )


def verify(request, cx, peer=None, instance=True):
    token = request.headers.get("authorization", "")
    require(
        token.startswith("Bearer ") and len(token) > 8,
        401,
        "NODE_REQUIRED",
        "需要节点凭据",
    )
    node = one(
        cx,
        "SELECT * FROM node WHERE token_hash=? AND revoked_at IS NULL",
        digest(token[7:]),
    )
    require(
        node and (peer is None or node["node_id"] == peer.node_id),
        401,
        "NODE_REQUIRED",
        "节点身份无效",
    )
    if instance:
        require(
            peer
            and node["node_instance_id"] == peer.node_instance_id
            and peer.hub_epoch == request.app.state.store.epoch
            and node["last_seen_at"]
            and node["last_seen_at"] > now() - LEASE,
            409,
            "STALE_INSTANCE",
            "请停止旧会话并重新登记",
        )
    return node


def directory(cx, epoch):
    items = rows(
        cx,
        "SELECT node_id,name,node_instance_id,version,capabilities,last_seen_at,revoked_at FROM node ORDER BY created_at",
    )
    for n in items:
        caps = json.loads(n.pop("capabilities") or "{}")
        n["online"] = bool(
            not n["revoked_at"]
            and caps.get("hub_epoch") == epoch
            and n["last_seen_at"]
            and n["last_seen_at"] > now() - LEASE
        )
        n["devices"] = caps.get("devices", [])
        n["driver"] = caps.get("driver")
        n["telemetry"] = caps.get("telemetry", {})
    return items


@router.get("/nodes")
def nodes(request: Request):
    with read(request) as (cx, _):
        return {"items": directory(cx, request.app.state.store.epoch)}


@router.post("/nodes/{key}/revoke")
def revoke(request: Request, key: str, data: Revoke):
    def apply(cx, who):
        n = find(cx, "node", key)
        match(request, n)
        require(not n["revoked_at"], 409, "REVOKED", "节点已撤销")
        require(
            not member(cx, key) or data.interrupt,
            409,
            "SESSION_BUSY",
            "撤销将中断采集，请先停发或确认中断",
        )
        cx.execute(
            "UPDATE node SET revoked_at=?,version=version+1 WHERE node_id=?",
            (now(), key),
        )
        return Change(
            "node.revoked",
            key,
            {"node_id": key, "version": n["version"] + 1, "reason": data.reason},
        )

    return command(request, data, apply, admin=True)


@wire.post("/pair")
def pair(request: Request, data: Pair):
    with request.app.state.store.transaction(True) as cx:
        result = cx.execute(
            """UPDATE invitation SET used_at=? WHERE used_at IS NULL AND expires_at>? AND kind='node' AND code_hash=? AND name=?""",
            (now(), now(), digest(data.code), data.name),
        )
        require(result.rowcount == 1, 403, "PAIRING_REQUIRED", "配对码失效或节点名不符")
        key, token = uid(), secrets.token_urlsafe(32)
        cx.execute(
            "INSERT INTO node(node_id,name,token_hash,created_at) VALUES(?,?,?,?)",
            (key, data.name, digest(token), now()),
        )
        emit(cx, "node.paired", key, 1)
        return {"node_id": key, "token": token, "protocol": 1}


@wire.post("/hello")
def hello(request: Request, data: Hello):
    store = request.app.state.store
    with store.transaction(True) as cx:
        n = verify(request, cx, data, False)
        current = json.loads(n["capabilities"] or "{}")
        caps = {
            "hub_epoch": store.epoch,
            "driver": data.driver,
            "devices": [b.model_dump() for b in data.devices],
        }
        same = n["node_instance_id"] == data.node_instance_id and all(
            current.get(k) == v for k, v in caps.items()
        )
        live = (
            current.get("hub_epoch") == store.epoch
            and n["last_seen_at"] > now() - LEASE
        )
        require(
            (same and live) or (not live and not member(cx, n["node_id"])),
            409,
            "NODE_BUSY",
            "节点实例仍在运行或会话未释放",
        )
        require(
            len({b.firmware_id for b in data.devices})
            == len({b.hardware_id for b in data.devices})
            == len({b.port for b in data.devices})
            == len(data.devices),
            422,
            "DEVICE_CONFLICT",
            "节点内设备编号、端口和硬件标识必须唯一",
        )
        if not same or not live:
            cx.execute(
                "UPDATE node SET node_instance_id=?,capabilities=?,last_seen_at=?,version=version+1 WHERE node_id=?",
                (data.node_instance_id, encode(caps), now(), data.node_id),
            )
            emit(cx, "node.hello", data.node_id, n["version"] + 1)
        return {
            "hub_epoch": store.epoch,
            "heartbeat_ms": 1000,
            "lease_ms": LEASE,
            "protocol": 1,
        }


@wire.post("/exchange")
def exchange(request: Request, data: Ping):
    store = request.app.state.store
    with store.transaction(True) as cx:
        n = verify(request, cx, data)
        caps = json.loads(n["capabilities"])
        require(caps["hub_epoch"] == store.epoch, 409, "STALE_INSTANCE", "需要重新登记")
        caps["telemetry"] = data.telemetry
        cx.execute(
            "UPDATE node SET last_seen_at=?,capabilities=? WHERE node_id=?",
            (now(), encode(caps), data.node_id),
        )
        return {
            "hub_epoch": store.epoch,
            "lease_ms": LEASE,
            "session": member(cx, data.node_id),
            "commands": [],
        }


def binding(request, run_id, item_id):
    store = request.app.state.store
    h = request.headers
    with store.transaction() as cx:
        node = verify(request, cx, instance=False)
        try:
            ctx = archive.Binding(
                node["node_id"],
                h["x-node-instance"],
                h["x-hub-epoch"],
                h["x-session-id"],
                int(h["x-generation"]),
                int(h["x-frame-epoch"]),
                h["x-package-id"],
            )
        except (ValueError, KeyError) as exc:
            raise Problem(422, "BAD_INPUT", "缺少有效的块上下文") from exc
        verify(request, cx, ctx)
        row = archive.lane(cx, item_id, ctx)
        require(row["run_id"] == run_id, 403, "WRONG_SCOPE", "不属于该录制请求")
        return ctx


@wire.put("/runs/{run_id}/items/{item_id}/chunks/{no}")
async def upload(request: Request, run_id: str, item_id: str, no: int):
    ctx = await run_in_threadpool(binding, request, run_id, item_id)
    require(
        request.headers.get("content-type") == "application/octet-stream",
        415,
        "BAD_CHUNK",
        "请上传 CSB1 块",
    )
    data = bytearray()
    async for part in request.stream():
        require(len(data) + len(part) <= MAX_BYTES, 413, "BAD_CHUNK", "超出块上限")
        data.extend(part)
    return await run_in_threadpool(
        archive.receive,
        request.app.state.store,
        ctx,
        item_id,
        no,
        bytes(data),
        request.headers.get("x-content-sha256", ""),
    )


@wire.put("/runs/{run_id}/items/{item_id}/end")
def end(request: Request, run_id: str, item_id: str, data: archive.End):
    ctx = binding(request, run_id, item_id)
    return archive.finish(request.app.state.store, ctx, item_id, data)


def node_app(store):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.store = store
    app.include_router(wire)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        return JSONResponse({"error": {"code": "BAD_INPUT"}}, status_code=422)

    @app.exception_handler(Problem)
    async def failed(request, exc):
        return JSONResponse({"error": exc.error}, status_code=exc.status)

    @app.middleware("http")
    async def boundary(request, next_call):
        if (
            request.url.scheme != "https"
            or "origin" in request.headers
            or "cookie" in request.headers
        ):
            return JSONResponse({"error": {"code": "WRONG_SCOPE"}}, 403)
        size = request.headers.get("content-length", "")
        if (
            not size.isdigit()
            or len(size) > 7
            or int(size) > MAX_BYTES
            or "transfer-encoding" in request.headers
        ):
            return JSONResponse({"error": {"code": "BODY_SIZE"}}, 413)
        response = await next_call(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
