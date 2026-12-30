"""Isolated Node ASGI endpoint and browser-side node directory."""

import json
import secrets
from typing import Literal

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import archive, checks, control, live
from .capacity import RANGE_PROTOCOL
from .frames import MAX_BYTES
from .http import Body, Change, Label, Problem, command, find, match, read, require
from .inventory import directory, register_identities, remember, stable_links, status
from .store import digest, emit, encode, now, one, uid

router = APIRouter()
wire = APIRouter(prefix="/node/v1")
LEASE = control.LEASE
HEARTBEAT_CACHE_MS = 3000


class Pair(Body):
    name: Label
    code: Label | None = None
    protocol: Literal[1]


class BoardInfo(Body):
    idle: bool
    physical_id: str = Field(pattern="^[0-9a-f]{12}$")
    firmware: Label
    build_id: Label
    built_at: Label | None
    boot_id: Label
    uptime_ms: int = Field(ge=0)
    reset_reason: int = Field(ge=0)
    psram_bytes: int = Field(ge=0)
    slots: int | None = Field(ge=0)
    protocols: list[int] = Field(max_length=8)
    bands: list[Literal["2.4", "5"]] = Field(max_length=2)
    modes: list[int] = Field(max_length=18)
    paths: list[Literal["usb", "ethernet", "cache", "air"]] = Field(max_length=4)


class Board(Body):
    info: BoardInfo | None = None
    firmware_id: int = Field(ge=0, le=2)
    hardware_id: Label
    port: Label
    path: Literal["usb", "ethernet", "cache", "air"] = "usb"
    cache_capacity: int | None = Field(default=None, ge=0)
    cache_fallback: bool = False
    air_fallback: bool = False
    firmware: str = ""


class Instance(Body):
    node_id: Label
    node_instance_id: Label


class Hello(Instance):
    protocol: Literal[1]
    readout_protocol: int | None = None
    driver: Label
    devices: list[Board] = Field(max_length=3)


class Presence(Body):
    firmware_id: int = Field(ge=0, le=2)
    result: Literal[
        "heartbeat",
        "reply",
        "timeout",
        "no_bridge",
        "bridge_error",
        "busy",
        "unsupported",
    ]
    age_ms: int = Field(default=0, ge=0, le=HEARTBEAT_CACHE_MS)
    via: Label | None = None


class Scan(Body):
    queue_protocol: Literal[1] | None = None
    trial_protocol: Literal[1] | None = None
    presence: list[Presence] | None = Field(default=None, max_length=3)
    refresh_id: Label | None = None
    # S31 USB + Ethernet, a wired C5 bridge, a wireless C5 in either role.
    devices: list[Board] = Field(max_length=5)
    ethernet: Literal["up", "no_reply", "no_interface", "unsupported"] | None = None


class Ping(Instance):
    scan: Scan | None = None
    hub_epoch: Label
    last_command_no: int = Field(ge=0)
    session_id: Label | None = None
    generation: int | None = None
    telemetry: dict = Field(default_factory=dict)


class ScanGate(Instance):
    hub_epoch: Label
    purpose: Literal["idle", "configure"]


@wire.post("/scan-gate")
def scan_gate(request: Request, data: ScanGate):
    """Agent holds PortGuard while reading this snapshot and probing idle links."""
    store = request.app.state.store
    with store.transaction() as cx:
        verify(request, cx, data)
        local = getattr(store, "local_modes", None)
        if (
            not local
            or one(
                cx, "SELECT 1 FROM mode_operation WHERE state IN ('queued','switching')"
            )
            or one(
                cx,
                "SELECT 1 FROM iq_run WHERE state IN ('queued','recording','stopping')",
            )
            or one(
                cx,
                "SELECT 1 FROM iq_observation WHERE state IN ('queued','observing','stopping')",
            )
            or (data.purpose == "idle" and member(cx, data.node_id))
        ):
            return {"pause": True}
        checks = []
        for board in local.boards.values():
            info = local.observed.get(board.mac)
            state = "unknown"
            if info:
                state = (
                    "csi"
                    if (
                        info.running == "csi"
                        and info.running_elf == board.csi_elf
                        and info.state == "valid"
                    )
                    else "blocked"
                )
            checks.append(
                {
                    "serial": board.serial,
                    "mac": board.mac,
                    "csi_elf": board.csi_elf,
                    "state": state,
                }
            )
        return {"pause": False, "checks": checks}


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
        "SELECT * FROM node WHERE token_hash IN (?,?) AND revoked_at IS NULL",
        digest(token[7:]),
        "trial:" + digest(token[7:]) if request.app.state.store.open_access else None,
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


@router.get("/inventory")
def inventory(request: Request):
    with read(request) as (cx, _):
        result = status(cx, request.app.state.store.epoch)
        network = getattr(request.app.state, "network", None)
        if network:
            result["network"] = network.info
        return result


class NetworkChoice(Body):
    adapter: str = Field(max_length=256)


@router.post("/network")
def change_network(request: Request, data: NetworkChoice):
    def apply(cx, who):
        net = getattr(request.app.state, "network", None)
        require(net is not None, 409, "STATIC_NETWORK", "未开启动态网络")
        state = status(cx, request.app.state.store.epoch)
        require(
            not state.get("binding") and not state.get("trial"),
            409,
            "SESSION_BUSY",
            "请先结束设备会话或试发",
        )
        require(
            not data.adapter
            or any(a["name"] == data.adapter for a in net.info["adapters"]),
            422,
            "NO_INTERFACE",
            "网卡不可用",
        )
        net.select(data.adapter)
        return Change("network.select", "hub", {"adapter": data.adapter})

    return command(request, data, apply, admin=True)


@router.post("/inventory/refresh")
def refresh(request: Request, data: Body):
    def apply(cx, who):
        pending, skipped = {}, []
        for n in directory(cx, request.app.state.store.epoch):
            if not n["online"]:
                continue
            key = n["node_id"]
            if not n["can_probe"] or member(cx, key):
                skipped.append(n["name"])
                continue
            caps = json.loads(find(cx, "node", key)["capabilities"])
            if now() - caps.get("requested_at", 0) > 5000 or not caps.get("refresh_id"):
                caps.update(refresh_id=uid(), requested_at=now())
                cx.execute(
                    "UPDATE node SET capabilities=? WHERE node_id=?",
                    (encode(caps), key),
                )
            pending[key] = caps["refresh_id"]
        return Change(
            "inventory.refresh", uid(), {"pending": pending, "skipped": skipped}
        )

    return command(request, data, apply)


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
        trial = request.app.state.store.open_access
        if not trial:
            require(data.code, 403, "PAIRING_REQUIRED", "需要节点配对码")
            result = cx.execute(
                """UPDATE invitation SET used_at=? WHERE used_at IS NULL AND expires_at>? AND kind='node' AND code_hash=? AND name=?""",
                (now(), now(), digest(data.code), data.name),
            )
            require(
                result.rowcount == 1, 403, "PAIRING_REQUIRED", "配对码失效或节点名不符"
            )
        key, token = uid(), secrets.token_urlsafe(32)
        cx.execute(
            "INSERT INTO node(node_id,name,token_hash,created_at) VALUES(?,?,?,?)",
            (key, data.name, ("trial:" if trial else "") + digest(token), now()),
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
            "readout_protocol": data.readout_protocol,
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
            caps["peer_ip"] = request.client.host if request.client else None
            caps["registration_id"] = uid()
            cx.execute(
                "UPDATE node SET node_instance_id=?,capabilities=?,last_seen_at=?,version=version+1 WHERE node_id=?",
                (data.node_instance_id, encode(caps), now(), data.node_id),
            )
            emit(cx, "node.hello", data.node_id, n["version"] + 1)
        return {
            "hub_epoch": store.epoch,
            # Older Agents ignore scan_guard, so do not grant those Agents
            # unrestricted scanning when a local IQ manifest is in use.
            "accept_scan": not hasattr(store, "local_modes"),
            "scan_guard": int(hasattr(store, "local_modes")),
            "accept_presence": True,
            "board_info": 1,
            "readout_protocol": RANGE_PROTOCOL,
            "queue_protocol": 1,
            "hub_hostname": getattr(store, "lan_hostname", None),
            "heartbeat_ms": 1000,
            "lease_ms": LEASE,
            "protocol": 1,
        }


def wired_ids(boards):
    return {b["firmware_id"] for b in boards if b["path"] in ("usb", "ethernet")}


@wire.post("/exchange")
def exchange(request: Request, data: Ping):
    store = request.app.state.store
    with store.transaction(True) as cx:
        n = verify(request, cx, data)
        caps = json.loads(n["capabilities"])
        require(caps["hub_epoch"] == store.epoch, 409, "STALE_INSTANCE", "需要重新登记")
        caps["peer_ip"] = request.client.host if request.client else None
        caps["telemetry"] = data.telemetry
        compatible = caps.get("readout_protocol") == RANGE_PROTOCOL
        session = member(cx, data.node_id)
        if data.scan and not session:
            boards = data.scan.devices
            require(
                len({(b.firmware_id, b.path) for b in boards})
                == len({b.hardware_id for b in boards})
                == len({b.port for b in boards})
                == len(boards),
                422,
                "DEVICE_CONFLICT",
                "扫描报告内设备路径或物理标识重复",
            )
            latest = [b.model_dump() for b in boards]
            if compatible:
                register_identities(cx, latest)
            caps["trial_protocol"] = data.scan.trial_protocol
            caps["queue_protocol"] = data.scan.queue_protocol
            stamp = now()
            prior_presence = caps.get("presence", {})
            if stable_links(latest) != stable_links(caps["devices"]):
                # Only compare real scans. The hello list may be a configured hint.
                if caps.get("scanned_at"):
                    for fid in wired_ids(caps["devices"]) - wired_ids(latest):
                        caps.setdefault("wired_lost_at", {})[str(fid)] = stamp
                caps["route_revision"] = caps.get("route_revision", 0) + 1
                caps.pop("checks", None)
                caps.pop("presence", None)
            if data.scan.presence is not None:
                wireless = {b.firmware_id for b in boards if b.path in ("air", "cache")}
                require(
                    {p.firmware_id for p in data.scan.presence} == wireless
                    and len(data.scan.presence) == len(wireless),
                    422,
                    "BAD_PRESENCE",
                    "无线核验与设备清单不匹配",
                )
                reports = {}
                for p in data.scan.presence:
                    key = str(p.firmware_id)
                    previous = caps.get("presence", {}).get(key, {})
                    seen = previous.get("seen_at")
                    proof = previous.get("proof_at", 0)
                    if p.result in ("reply", "heartbeat"):
                        seen = stamp - p.age_ms
                        # Age is sampled before INFO and transport. A repeated
                        # broadcast can look newer on arrival. After cable loss
                        # allow a nonce reply immediately, or wait out the cache.
                        proof = max(
                            proof,
                            stamp
                            if p.result == "reply"
                            else stamp - HEARTBEAT_CACHE_MS,
                        )
                    misses = 0
                    if p.result == "timeout":
                        # INFO changes invalidate positive checks for the whole
                        # node, but cannot undo consecutive misses via this relay.
                        prior = prior_presence.get(key, {})
                        if (
                            prior.get("result") == "timeout"
                            and prior.get("via") == p.via
                        ):
                            misses = prior["misses"]
                        misses += 1
                    reports[key] = {
                        **p.model_dump(),
                        "seen_at": seen,
                        "proof_at": proof,
                        "at": stamp,
                        "misses": misses,
                        "manual": bool(data.scan.refresh_id),
                    }
                caps.update(can_probe=True, presence=reports)
                if data.scan.refresh_id and data.scan.refresh_id == caps.get(
                    "refresh_id"
                ):
                    caps["completed_refresh"] = caps.pop("refresh_id")
            caps.update(devices=latest, ethernet=data.scan.ethernet, scanned_at=now())
        if session or now() - caps.get("requested_at", 0) > 5000:
            caps.pop("refresh_id", None)
        cx.execute(
            "UPDATE node SET last_seen_at=?,capabilities=? WHERE node_id=?",
            (now(), encode(caps), data.node_id),
        )
        if compatible and data.scan and not session:
            checks.recover_released(cx, store.epoch)
        return {
            "hub_epoch": store.epoch,
            "lease_ms": LEASE,
            "session": session,
            "refresh_id": caps.get("refresh_id"),
            "commands": control.inbox(cx, n, data.last_command_no)
            if compatible
            else [],
        }


class Answer(Instance):
    hub_epoch: Label
    command_no: int
    ok: bool
    error: str = ""
    evidence: dict = Field(default_factory=dict)


@wire.put("/commands/{key}/ack")
def answer(request: Request, key: str, data: Answer):
    with request.app.state.store.transaction(True) as cx:
        node = verify(request, cx, data)
        cmd = one(
            cx,
            "SELECT * FROM node_command WHERE command_id=? AND node_id=? AND node_instance_id=? AND hub_epoch=? AND command_no=?",
            key,
            data.node_id,
            data.node_instance_id,
            data.hub_epoch,
            data.command_no,
        )
        require(cmd, 403, "WRONG_SCOPE", "命令不属于当前节点")
        result = encode(data.model_dump())
        if cmd["state"] == "ack":
            require(result == cmd["result"], 409, "ACK_CONFLICT", "应答已改变")
            return {"state": "ack"}
        require(
            cmd["state"] == "queued" and now() <= cmd["deadline"],
            409,
            "EXPIRED",
            "命令已撤销或过期",
        )
        p = json.loads(cmd["payload"])
        if data.ok:
            e = data.evidence
            expected = {
                "trial_prepare": "prepared",
                "trial_tx": "started",
                "trial_drain": "drained",
                "trial_stop": "stopped",
                "configure": "configured",
                "prepare": "prepared",
                "drain": "drained",
                "abort": "aborted",
                "stop": "stopped",
            }.get(cmd["type"])
            if cmd["stage"] == "listen":
                expected = (
                    "bridge_pending"
                    if p["config"]["tx_path"] == "air" and "tx" in p["assigned_roles"]
                    else "listening"
                )
            if cmd["stage"] == "transmit":
                expected = "started"
            require(
                e.get("state") == expected
                and e.get("config_hash") == p["config_hash"]
                and e.get("frame_epoch") == p["frame_epoch"],
                409,
                "BAD_EVIDENCE",
                "应答状态、配置或代次与请求不符",
            )
            if cmd["type"] in ("prepare", "configure", "trial_prepare"):
                for r in p["assigned_roles"]:
                    b = p["devices"][r]
                    report = (
                        e.get("boards", {}).get(r, {})
                        if isinstance(e.get("boards"), dict)
                        else {}
                    )
                    require(
                        isinstance(report, dict)
                        and report.get("hardware_id") == b["hardware_id"]
                        and report.get("firmware_id") == b["firmware_id"]
                        and report.get("channel") == p["config"]["channel"]
                        and report.get("mode_id") == p["config"]["mode_id"],
                        409,
                        "BAD_EVIDENCE",
                        "设备应答与配置不一致",
                        role=r,
                    )
                    if b["path"] == "cache":
                        cap = report.get("cache_capacity")
                        require(
                            isinstance(cap, int)
                            and cap >= p.get("required_slots", p.get("target_count", 1))
                            and report.get("count") == 0,
                            409,
                            "CACHE_UNAVAILABLE",
                            "缓存未就绪",
                            role=r,
                        )
        if cmd["type"] in ("configure", "prepare"):
            remember(cx, node, p, data)
        cx.execute(
            "UPDATE node_command SET state='ack',result=?,answered_at=? WHERE command_id=?",
            (result, now(), key),
        )
        return {"state": "ack"}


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


@wire.post("/live")
def push(request: Request, data: live.Batch):
    store = request.app.state.store
    with store.transaction() as cx:
        verify(request, cx, data)
        frames = live.validate(cx, control.detail(cx, data.session_id), data)
    store.live.put(data, frames)
    return {"display_only": True}


@router.get("/sessions/{key}/live")
def view(
    request: Request,
    key: str,
    role: str,
    after: int | None = Query(default=None, ge=0),
    limit: int = Query(default=200, ge=1, le=200),
    frame_epoch: int | None = None,
):
    with read(request) as (cx, _):
        s = control.detail(cx, key)
        require(
            s["state"] in ("configuring", "ready", "stopping"),
            409,
            "STALE_PREVIEW",
            "会话已结束",
        )
        ctx = live.context(cx, s, role)
    if frame_epoch != ctx["frame_epoch"] and frame_epoch is not None:
        after = None
    return request.app.state.store.live.get(ctx, after, limit)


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
