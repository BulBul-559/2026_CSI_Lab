"""Hub-owned mode changes. Binding and image authority stay server-side."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from threading import Event
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import control, joint_lock, recording
from .hardware.iq_mode import ModeError, ModeInfo, ModeTarget, ModeTransaction
from .http import (
    Body,
    Change,
    Label,
    command,
    find,
    identity,
    read,
    require,
    session_key,
    session_token,
)
from .store import digest, emit, encode, now, one, rows

router = APIRouter()
log = logging.getLogger(__name__)
ACTIVE = "('queued','switching')"


@dataclass(frozen=True)
class WiredBinding:
    model: Literal["C5", "S31"]
    csi_elf: str
    iq_elf: str
    bridge: bool = False
    alternative_path: bool = False
    via: str | None = None


class Target(Body):
    device_id: Label
    version: int = Field(ge=1)
    boot_id: str = Field(pattern="^[0-9a-f]{16}$")
    target: Literal["csi", "iq"]


class Operation(Body):
    operation_id: str = Field(pattern="^[A-Za-z0-9_.:-]{1,80}$")
    targets: list[Target] = Field(min_length=1, max_length=64)


def active(cx):
    return one(cx, f"SELECT operation_id FROM mode_operation WHERE state IN {ACTIVE}")


def _busy(cx):
    return (
        control.current(cx)
        or one(
            cx,
            "SELECT 1 FROM iq_observation WHERE state IN ('queued','observing','stopping')",
        )
        or one(
            cx, "SELECT 1 FROM iq_run WHERE state IN ('queued','recording','stopping')"
        )
        or recording.active_run(cx)
        or joint_lock.holder(cx)
        or one(cx, "SELECT 1 FROM device_check WHERE state='recovering'")
    )


def _set(cx, key, state, *, results=None, error=None):
    row = one(
        cx,
        f"SELECT version FROM mode_operation WHERE operation_id=? AND state IN {ACTIVE}",
        key,
    )
    if row:
        version = row["version"] + 1
        cx.execute(
            """UPDATE mode_operation SET state=?,version=?,updated_at=?,results=?,error=? WHERE operation_id=?""",
            (state, version, now(), encode(results or []), error, key),
        )
        emit(cx, "mode." + state, key, version)


def recover(cx):
    """Quarantine the previous attempt. Reopening the Hub performs no I/O."""
    for op in rows(
        cx, f"SELECT operation_id FROM mode_operation WHERE state IN {ACTIVE}"
    ):
        _set(cx, op["operation_id"], "isolated", error="HUB_RESTARTED")


def _detail(cx, key):
    entry = one(
        cx,
        """SELECT operation_id,generation,state,version,targets,results,error,created_at,
        updated_at,deadline FROM mode_operation WHERE operation_id=?""",
        key,
    )
    require(entry, 404, "NOT_FOUND", "找不到该切换记录")
    for column in ("targets", "results"):
        entry[column] = json.loads(entry[column])
    return entry


class ModeService:
    def __init__(self, store, transport=None, bindings=None):
        self.store = store
        self.transport = transport
        self.bindings = dict(bindings or {})
        self.stopping = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="iq-mode")
        for mac, b in self.bindings.items():
            # Validate the complete trusted pair before accepting any request.
            ModeTarget(mac, "0" * 16, "iq", b.csi_elf, b.iq_elf)

    def close(self):
        self.stopping.set()
        self.pool.shutdown(wait=True)

    def binding(self, device):
        if self.transport is None or self.stopping.is_set():
            return None
        b = self.bindings.get(device["physical_id"])
        return b if b and b.model == device["model"] else None

    def submit(self, key, token):
        try:
            self.pool.submit(self._run, key, token)
        except RuntimeError:
            with self.store.transaction(True) as cx:
                _set(cx, key, "isolated", error="HUB_STOPPING")

    def _authorized(self, op, token):
        if self.stopping.is_set() or now() >= op["deadline"]:
            return False
        with self.store.transaction() as cx:
            if _busy(cx) or not one(
                cx,
                """
               SELECT 1 FROM mode_operation m JOIN client_session s USING(client_id,operator_id)
               JOIN client c USING(client_id) JOIN operator o USING(operator_id)
               WHERE m.operation_id=? AND m.state='switching' AND m.hub_epoch=?
               AND s.token_hash=? AND s.expires_at>? AND c.local AND c.revoked_at IS NULL AND o.active
            """,
                op["operation_id"],
                self.store.epoch,
                token,
                now(),
            ):
                return False
            return all(
                one(
                    cx,
                    "SELECT 1 FROM device WHERE device_id=? AND physical_id=? AND version=?",
                    t["device_id"],
                    t["physical_id"],
                    t["version"],
                )
                for t in op["targets"]
            )

    def _run(self, key, token):
        try:
            with self.store.transaction(True) as cx:
                op = _detail(cx, key)
                if op["state"] != "queued":
                    return
                _set(cx, key, "switching")
            results, state, error = self._switch(op, token)
        except Exception:
            log.exception("mode transaction failed for %s", key)
            results, state, error = [], "isolated", "MODE_TRANSACTION_FAILED"
        with self.store.transaction(True) as cx:
            _set(cx, key, state, results=results, error=error)

    def _switch(self, op, token):
        txn = ModeTransaction(
            self.transport,
            generation=op["generation"],
            authorized=lambda: self._authorized(op, token),
        )
        targets = []
        for t in op["targets"]:
            mac = t["physical_id"]
            b = self.bindings[mac]
            targets.append(
                ModeTarget(
                    mac,
                    t["boot_id"],
                    t["target"],
                    b.csi_elf,
                    b.iq_elf,
                    b.bridge,
                    b.alternative_path,
                )
            )
        results = txn.switch(targets)
        summary = []
        for t in op["targets"]:
            mac = t["physical_id"]
            result = results[mac]
            recovered = (txn.recovery or {}).get(mac)
            summary.append(
                {
                    "device_id": t["device_id"],
                    **asdict(result),
                    "recovery": asdict(recovered) if recovered else None,
                }
            )
        if all(r.success for r in results.values()):
            return summary, "completed", None
        first = next((r.error for r in results.values() if r.error), "MODE_FAILED")
        unsafe = any(r.status == "isolated" for r in results.values()) or any(
            not r.success for r in (txn.recovery or {}).values()
        )
        return summary, "isolated" if unsafe else "failed", first


@router.get("/devices/{device_id}/capabilities")
def capabilities(request: Request, device_id: str):
    return _capabilities(request, device_id, probe_radio=False)


@router.post("/devices/{device_id}/probe-bridge")
def probe_bridge(request: Request, device_id: str):
    return _capabilities(request, device_id, probe_radio=True)


def _capabilities(request, device_id, *, probe_radio):
    service = request.app.state.iq_modes
    with read(request, admin=True) as (cx, _):
        if probe_radio:
            identity(request, cx, admin=True, write=True)
        device = find(cx, "device", device_id)
        b = service.binding(device)
        op = active(cx)
        result = {
            k: device[k] for k in ("device_id", "physical_id", "model", "version")
        }
        result.update(
            configured=b is not None,
            via=b.via if b else None,
            available=False,
            can_switch=False,
            reason=None,
            application=None,
            boot_id=None,
            state=None,
            idle=None,
            running_elf=None,
            other_elf=None,
            last_op=None,
            operation_id=op and op["operation_id"],
        )
        if not b:
            return {
                **result,
                "reason": "未配置受信双应用及控制路径，保留原设备功能",
            }
        if op or _busy(cx):
            return {**result, "reason": "设备会话、清场或切换中，暂不探测"}
        if b.via and not probe_radio:
            return {
                **result,
                "reason": "通过 CH11 无线桥核对应用会发送管理帧。此处只核验应用，无线监听需在采集计划另行核验。",
            }
    # Serialize a single bounded MINFO with reservations. Do not poll the
    # serial port from a UI while a transaction owns it.
    mac = device["physical_id"]
    with service.store.transaction(True) as cx:
        if (
            active(cx)
            or _busy(cx)
            or service.binding(find(cx, "device", device_id)) != b
        ):
            return {**result, "reason": "设备已被占用或已变化"}
        try:
            if b.via:
                info = ModeInfo.parse(
                    service.transport.exchange(
                        mac, b"MINFO\n", 2.0, refresh_bridge=True
                    )
                )
            else:
                info = ModeInfo.parse(service.transport.exchange(mac, b"MINFO\n", 0.5))
        except (ModeError, OSError):
            if b.via:
                return {
                    **result,
                    "reason": "无线核验失败，请核对 CH11 桥、节点电源与双应用镜像",
                }
            return {**result, "reason": "未收到有效的双应用状态，请核对有线连接与版本"}
    if info.mac != mac:
        return {**result, "reason": "有线设备物理标识不匹配"}
    result.update(
        available=True,
        application=info.running,
        boot_id=info.boot,
        state=info.state,
        idle=info.idle,
        running_elf=info.running_elf,
        other_elf=info.other_elf,
        last_op=info.last_op,
    )
    pair = (b.csi_elf, b.iq_elf) if info.running == "csi" else (b.iq_elf, b.csi_elf)
    if pair != (info.running_elf, info.other_elf):
        result["reason"] = "应用摘要与受信清单不符"
    elif info.state != "valid" or not info.idle:
        result["reason"] = "板卡未空闲或应用未通过确认"
    elif b.bridge and not b.alternative_path:
        result["reason"] = "切换桥接板前需要验证替代控制路径"
    else:
        result["can_switch"] = True
    return result


@router.post("/mode-operations")
def switch(request: Request, body: Operation):
    service = request.app.state.iq_modes
    created = False
    key = body.operation_id

    def apply(cx, who):
        nonlocal created
        fingerprint = digest(
            encode([who["client_id"], who["operator_id"], body.model_dump()])
        )
        old = one(
            cx, "SELECT request_hash FROM mode_operation WHERE operation_id=?", key
        )
        if old:
            require(
                old["request_hash"] == fingerprint,
                409,
                "MODE_OPERATION_CONFLICT",
                "操作 ID 已用于其他请求",
            )
            return Change("mode.replayed", key, _detail(cx, key))
        require(
            not active(cx) and not _busy(cx),
            409,
            "MODE_BUSY",
            "请先释放采集、队列和切换会话",
        )
        targets = {}
        for t in body.targets:
            d = find(cx, "device", t.device_id)
            require(
                d["version"] == t.version,
                409,
                "DEVICE_CHANGED",
                "设备信息已变化，请重新核验",
            )
            require(
                service.binding(d),
                409,
                "MODE_UNSUPPORTED",
                "该板卡尚未配置受信双应用与控制路径",
            )
            mac = d["physical_id"]
            if service.binding(d).via:
                observed = service.transport.observed.get(mac)
                require(
                    observed
                    and observed.boot == t.boot_id
                    and mac in service.transport.routes,
                    409,
                    "MODE_PROBE_REQUIRED",
                    "请先核验无线桥和当前板卡",
                )
            item = {**t.model_dump(), "physical_id": mac}
            require(
                targets.setdefault(mac, item) == item,
                422,
                "MODE_TARGET_CONFLICT",
                "同一设备存在互相冲突的切换要求",
            )
        generation = one(
            cx, "SELECT coalesce(max(generation),0)+1 AS n FROM mode_operation"
        )["n"]
        require(
            generation <= 2147483647, 409, "MODE_GENERATION", "切换代次超出设备范围"
        )
        start = now()
        cx.execute(
            """INSERT INTO mode_operation(operation_id,hub_epoch,generation,client_id,operator_id,
                   request_hash,targets,state,created_at,updated_at,deadline)
                   VALUES(?,?,?,?,?,?,?,'queued',?,?,?)""",
            (
                key,
                service.store.epoch,
                generation,
                who["client_id"],
                who["operator_id"],
                fingerprint,
                encode(list(targets.values())),
                start,
                start,
                start + 120000,
            ),
        )
        created = True
        return Change(
            "mode.queued",
            key,
            {
                "operation_id": key,
                "state": "queued",
                "version": 1,
                "url": f"/api/v1/mode-operations/{key}",
            },
            202,
        )

    reply = command(request, body, apply, admin=True)
    if created:
        service.submit(key, session_key(request, session_token(request)))
    return reply


@router.get("/mode-operations/{operation_id}")
def operation(request: Request, operation_id: str):
    with read(request, admin=True) as (cx, _):
        return _detail(cx, operation_id)
