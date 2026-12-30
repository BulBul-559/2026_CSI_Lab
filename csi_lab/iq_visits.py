"""Same-location visits. Only the next verified, confirmed run can reserve hardware."""

import json
import logging
import re
import shutil
from typing import Literal

from fastapi import APIRouter, Request

from . import iq_archive, iq_modes, iq_plans, plans
from .hardware import iq_uart_blocks
from .http import (
    Body,
    Change,
    Label,
    Problem,
    command,
    find,
    read,
    require,
    session_key,
    session_token,
)
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter()
log = logging.getLogger(__name__)
MAX_BYTES = 256 * 1024 * 1024


def plan_inputs(cx, plan_id):
    version = find(cx, "plan_version", plan_id)
    task = plans.detail_task(cx, version["task_id"], csi_only=False)
    require(task["kind"] == "iq", 409, "WRONG_KIND", "请使用 IQ 采集计划")
    inputs = json.loads(version["inputs"])
    plan_hash = inputs.pop("plan_hash")
    require(
        task["active_plan_version_id"] == plan_id
        and version["state"] == "published"
        and plan_hash == version["preview_hash"] == digest(encode(inputs))
        and inputs["plan"] == task["radio"],
        409,
        "PLAN_CHANGED",
        "请刷新 IQ 计划",
    )
    return inputs, plan_hash


def _board(inputs, device_id, role):
    return next(
        (
            b
            for b in inputs["schedule"]["boards"]
            if b["device_id"] == device_id and b["roles"] == [role]
        ),
        None,
    )


def reason(service, inputs):
    p = inputs["plan"]
    radio = "wireless" in (p["data_path"], p["control_path"])
    if radio and not iq_plans.wireless_snapshot(inputs):
        return "无线试验仅支持双 C5 桥接、CH11、单接收板单轮独立监听和采样窗内静默"
    if not radio and not (
        p["source"] == "listen"
        and p["sync"]["method"] == "free"
        and len(p["rx"]) == 1
        and p["data_path"] == p["control_path"] == "wired"
        and p["capture"]["interval"] == "after_drain"
        and len(inputs["schedule"]["frequencies_hz"]) == 1
    ):
        return "当前仅支持有线单板、固定频率、回读后继续的独立监听"
    profile = inputs["schedule"]["profiles"][p["rx"][0]["role"]]
    if 2 * profile["sample_count"] * p["capture"]["rounds"] > MAX_BYTES:
        return "单站原始快照总量不能超过 256 MiB，请减少轮次"
    if service.adapter is None or service.stopping.is_set():
        return f"未配置本机{'无线' if radio else '有线'} IQ 采样能力清单，仅可查看计划与回放"
    board = _board(inputs, p["rx"][0]["device"], "rx")
    mac = board and board["physical_id"]
    entry = (mac, profile["id"], p["center_hz"])
    if not mac or entry not in service.adapter.choices():
        if profile["id"] == iq_uart_blocks.PROFILE:
            return "未登记此 S31 长快照档位。若使用 IQB1 试验回读，需核对专用镜像、有线接法和 2462 MHz 设置"
        if profile["id"] == iq_uart_blocks.SHORT_PROFILE:
            return "未登记此 S31 短快照档位。若使用 IQB1 试验回读，需核对双长度镜像、软件复位和 2462 MHz 设置"
        return "本机未登记此接收板、采样档位和中心频率的实测能力"
    route = getattr(service.adapter, "route", None)
    if (route(*entry) if route else "wired") != p["data_path"]:
        return "计划控制与回读路径和本机登记不符"
    if radio:
        bridge = _board(inputs, p["bridge"], "bridge")
        via = getattr(service.adapter, "bridge_mac", None)
        if (
            not bridge
            or not bridge["physical_id"]
            or bridge["physical_id"] == mac
            or not via
            or via(mac) != bridge["physical_id"]
        ):
            return "计划桥接板与接收板的受信无线绑定不符"
    return None


def snapshot(
    cx,
    service,
    key,
    expected,
    cache=None,
    *,
    management_confirmed=False,
    transmission_confirmed=False,
    session_version=None,
):
    station = plans.station_info(cx, key)
    inputs, plan_hash = plan_inputs(cx, station["plan_version_id"])
    require(
        plan_hash == expected and not station["skip_reason"],
        409,
        "PLAN_CHANGED",
        "请核对当前计划和站次",
    )
    plans.editable(cx, find(cx, "job", inputs["job_id"])["scene_version_id"])
    scheduled = inputs["plan"]["source"] == "scheduled"
    if not scheduled:
        blocked = reason(service, inputs)
        require(not blocked, 409, "IQ_UNAVAILABLE", blocked)
    require(
        not iq_modes.active(cx) and not iq_modes._busy(cx),
        409,
        "IQ_BUSY",
        "请先释放采集、队列和切换会话",
    )
    require(
        not one(
            cx,
            "SELECT 1 FROM iq_run WHERE station_id=? AND state='pending_review'",
            key,
        ),
        409,
        "IQ_REVIEW_REQUIRED",
        "请先审核本站上一组 IQ 数据",
    )
    p = inputs["plan"]
    if scheduled:
        from .iq_scheduled import prepare

        require(cache is None, 409, "IQ_UNAVAILABLE", "主动测量不允许联合自动发射")
        return prepare(
            cx,
            service,
            inputs,
            plan_hash,
            station,
            transmission_confirmed,
            session_version,
        )
    rx = p["rx"][0]
    d = find(cx, "device", rx["device"])
    board = _board(inputs, rx["device"], "rx")
    require(
        d["physical_id"]
        and d["physical_id"] == board["physical_id"]
        and d["model"] == board["model"],
        409,
        "DEVICE_CHANGED",
        "请检查物理身份和计划绑定",
    )
    radio = p["control_path"] == "wireless"
    extra = {}
    if radio:
        require(
            cache is None,
            409,
            "IQ_UNAVAILABLE",
            "联合到访仅开放有线独立监听，无线试验请使用单站核验",
        )
        require(
            management_confirmed is True and type(session_version) is int,
            409,
            "IQ_MANAGEMENT_CONFIRM",
            "请在单站页面确认允许 CH11 无线管理通信",
        )
        bridge = find(cx, "device", p["bridge"])
        require(
            bridge["model"] == d["model"] == "C5"
            and bridge["physical_id"]
            == _board(inputs, p["bridge"], "bridge")["physical_id"],
            409,
            "DEVICE_CHANGED",
            "桥接板物理身份已变化，请重新核对",
        )
        extra = {
            "session_version": session_version,
            "bridge_device_id": bridge["device_id"],
            "bridge_device_version": bridge["version"],
            "bridge_device_name": bridge["alias"] or bridge["label"],
        }
    profile = inputs["schedule"]["profiles"][rx["role"]]
    total = profile["sample_count"] * 2 * p["capture"]["rounds"]
    require(
        shutil.disk_usage(service.store.root).free >= total + 64 * 1024 * 1024,
        409,
        "IQ_STORAGE",
        "原始段及安全余量所需空间不足",
    )
    try:
        cache_key = (d["physical_id"], profile["id"], p["center_hz"])
        if cache is None:
            cache = {}
        if cache_key not in cache:
            cache[cache_key] = service.adapter.preflight(d, profile, p["center_hz"])
        pre = cache[cache_key]
    except (OSError, RuntimeError, ValueError) as exc:
        raise Problem(409, "IQ_UNAVAILABLE", str(exc)[:500] or "设备预检失败") from exc
    require(
        pre.get("physical_id") == d["physical_id"]
        and pre.get("board") == d["model"]
        and pre.get("profile") == rx["profile"]
        and pre.get("center_hz") == p["center_hz"]
        and pre.get("sample_rate_hz") == profile["sample_rate_hz"]
        and pre.get("sample_count") == profile["sample_count"]
        and re.fullmatch("[0-9a-f]{16}", pre.get("boot_id") or "")
        and re.fullmatch("[0-9a-f]{64}", pre.get("iq_elf") or "")
        and pre.get("application") in ("iq", "csi")
        and (pre.get("readout") == "iqw1") == radio
        and pre.get("order") in ("IQ", "QI")
        and type(pre.get("order_verified")) is bool,
        409,
        "IQ_PREFLIGHT",
        "设备预检与计划不符",
    )
    if radio:
        require(
            pre.get("experimental") is True
            and pre["application"] == "csi"
            and pre["order_verified"] is False
            and pre.get("silence_verified") is False
            and pre.get("bridge_mac") == bridge["physical_id"]
            and re.fullmatch("[a-f0-9]{16}", pre.get("bridge_boot_id") or "")
            and all(
                re.fullmatch("[a-f0-9]{64}", pre.get(k) or "")
                for k in ("csi_elf", "bridge_csi_elf", "bridge_iq_elf")
            )
            and pre["bridge_csi_elf"] != pre["bridge_iq_elf"]
            and pre["csi_elf"] != pre["iq_elf"],
            409,
            "IQ_PREFLIGHT",
            "无线接收板与桥接板须均已确认处于 CSI，且双应用信息完整",
        )
    require(
        p["silence"] == "window" or pre.get("silence_verified") is True,
        409,
        "IQ_SILENCE",
        "尚未验证全程静默，不可按此计划启动",
    )
    previous = one(
        cx,
        "SELECT run_id FROM iq_run WHERE station_id=? ORDER BY rowid DESC LIMIT 1",
        key,
    )
    return {
        "station": station,
        "previous_run_id": previous and previous["run_id"],
        "position_source": "confirmed_plan",
        "job_id": inputs["job_id"],
        "plan": p,
        "preflight": pre,
        "model": d["model"],
        "device_version": d["version"],
        "device_name": d["alias"] or d["label"],
        **extra,
    }


def remember(cx, service, who, station_id, plan_id, snapshot):
    token, expires = uid(), now() + 60_000
    cx.execute(
        "DELETE FROM iq_confirmation WHERE expires_at<=? OR client_id=?",
        (now(), who["client_id"]),
    )
    cx.execute(
        "INSERT INTO iq_confirmation VALUES(?,?,?,?,?,?,?,?,NULL)",
        (
            token,
            station_id,
            plan_id,
            who["client_id"],
            who["operator_id"],
            service.store.epoch,
            digest(encode(snapshot)),
            expires,
        ),
    )
    return token, expires


def confirmation_for(cx, service, who, station_id, body):
    require(body.position_confirmed, 422, "IQ_CONFIRM", "请核对并确认实际接收位置")
    confirmation = one(
        cx,
        """SELECT * FROM iq_confirmation WHERE confirmation_id=?
         AND station_id=? AND client_id=? AND operator_id=? AND hub_epoch=?
         AND consumed_at IS NULL AND expires_at>?""",
        body.confirmation_id,
        station_id,
        who["client_id"],
        who["operator_id"],
        service.store.epoch,
        now(),
    )
    require(confirmation, 409, "IQ_CONFIRM", "请重新预检并确认")
    return confirmation


def consume(cx, confirmation, snapshot):
    stamp = now()
    require(
        stamp < confirmation["expires_at"]
        and digest(encode(snapshot)) == confirmation["fingerprint"],
        409,
        "IQ_CONFIRM",
        "设备、计划或确认已变化，请重新预检",
    )
    cx.execute(
        "UPDATE iq_confirmation SET consumed_at=? WHERE consumed_at IS NULL",
        (stamp,),
    )


def enqueue(cx, service, who, key, plan_hash, snapshot):
    stamp = now()
    station_id = snapshot["station"]["station_id"]
    rounds = snapshot["plan"]["capture"]["rounds"]
    first_item = uid()
    if snapshot["preflight"].get("readout") == "anchor":
        first, second = snapshot["lanes"]
        first["item_id"], second["item_id"] = first_item, uid()
    # Bound the lease even if the transport becomes unresponsive.
    deadline = (
        stamp + 120_000 + rounds * (30_000 + snapshot["preflight"]["sample_count"] // 4)
    )
    cx.execute(
        """INSERT INTO iq_run(run_id,package_id,item_id,station_id,plan_version_id,
        plan_hash,device_id,client_id,operator_id,hub_epoch,rounds,snapshot,state,created_at,updated_at,deadline)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?,?)""",
        (
            key,
            uid(),
            first_item,
            station_id,
            snapshot["station"]["plan_version_id"],
            plan_hash,
            snapshot["lanes"][0]["device_id"]
            if "lanes" in snapshot
            else snapshot["plan"]["rx"][0]["device"],
            who["client_id"],
            who["operator_id"],
            service.store.epoch,
            rounds,
            encode(snapshot),
            stamp,
            stamp,
            deadline,
        ),
    )
    cx.execute(
        """UPDATE station SET first_triggered_at=coalesce(first_triggered_at,?),
               version=version+1,updated_at=? WHERE station_id=?""",
        (stamp, stamp, station_id),
    )


class VisitPlan(Body):
    visit_hash: Label
    scope: Literal["remaining", "rejected"]
    mode: Literal["manual", "batch"] = "manual"


class VisitStart(VisitPlan):
    confirmation_id: Label
    position_confirmed: bool


class VisitStop(Body):
    visit_id: Label


def _binding(inputs):
    p = inputs["plan"]
    if (
        p["source"] != "listen"
        or len(p["rx"]) != 1
        or p["control_path"] != "wired"
        or p["data_path"] != "wired"
        or p["sync"]["method"] != "free"
    ):
        return None
    rx = p["rx"][0]
    return (
        rx["device"],
        rx["role"],
        rx["movement"],
        inputs["schedule"]["boards"][0]["physical_id"],
    )


def _candidates(cx, station_id):
    """Repeated visits to one UE remain distinct even when the route order differs."""
    origin = plans.station_info(cx, station_id)
    inputs, plan_hash = plan_inputs(cx, origin["plan_version_id"])
    binding = _binding(inputs)
    if not binding:
        yield origin, inputs, plan_hash
        return
    placement = origin["rx"][0]
    matches = rows(
        cx,
        """WITH same_point AS (
           SELECT s.station_id,s.task_id,t.created_at,ps.plan_version_id,
           row_number() OVER (PARTITION BY s.task_id ORDER BY ps.ordinal) AS occurrence
           FROM visible_task t JOIN visible_station s USING(task_id)
           JOIN plan_station ps ON ps.station_id=s.station_id AND ps.plan_version_id=t.active_plan_version_id
           JOIN station_rx r ON r.plan_version_id=ps.plan_version_id AND r.station_id=ps.station_id
           WHERE t.job_id=? AND t.kind='iq' AND r.location_id=? AND r.role=? AND r.orientation IS ?)
           SELECT * FROM same_point WHERE occurrence=(SELECT occurrence FROM same_point WHERE station_id=?)
           ORDER BY created_at,task_id""",
        inputs["job_id"],
        placement["location_id"],
        placement["role"],
        encode(placement["orientation"]) if placement["orientation"] else None,
        station_id,
    )
    for row in matches:
        other, other_hash = plan_inputs(cx, row["plan_version_id"])
        if _binding(other) == binding:
            yield plans.station_info(cx, row["station_id"]), other, other_hash


def describe(cx, service, station_id):
    data = {
        "items": [],
        "waiting_review": [],
        "remaining": [],
        "rejected": [],
        "active_run_id": None,
    }
    for station, inputs, plan_hash in _candidates(cx, station_id):
        key = station["station_id"]
        latest = one(
            cx,
            """SELECT run_id,state,error,version,rounds,created_at,updated_at,
                     json_extract(snapshot,'$.visit.visit_id') visit_id,
                     json_extract(recovery,'$.visit_error') visit_error
                     FROM iq_run WHERE station_id=? ORDER BY rowid DESC LIMIT 1""",
            key,
        )
        p = inputs["plan"]
        blocked = station["skip_reason"] or reason(service, inputs)
        data["items"].append(
            {
                "station_id": key,
                "plan_hash": plan_hash,
                "name": inputs["name"],
                "plan_version_id": station["plan_version_id"],
                "center_hz": p["center_hz"],
                "rounds": p["capture"]["rounds"],
                "profile": p["rx"][0]["profile"],
                "available": not blocked,
                "reason": blocked,
                "latest": latest,
            }
        )
        state = latest and latest["state"]
        if state in ("queued", "recording", "stopping"):
            data["active_run_id"] = latest["run_id"]
        elif state == "pending_review":
            data["waiting_review"].append(key)
        elif not blocked and state == "rejected":
            data["rejected"].append(key)
        elif not blocked and state in (None, "interrupted", "incomplete"):
            data["remaining"].append(key)
    data["visit_hash"] = digest(encode([station_id, data["items"]]))
    return data


@router.get("/stations/{station_id}/visit")
def visit(request: Request, station_id: str):
    with read(request) as (cx, _):
        return describe(cx, request.app.state.iq_recording, station_id)


def _preview(cx, service, station_id, body):
    data = describe(cx, service, station_id)
    require(
        data["visit_hash"] == body.visit_hash,
        409,
        "IQ_VISIT_CHANGED",
        "本站状态已变化，请重新核对",
    )
    require(
        not data["active_run_id"] and not data["waiting_review"],
        409,
        "IQ_REVIEW_REQUIRED",
        "请先等待接收结束并完成本站复核",
    )
    targets = data[body.scope]
    if body.mode == "manual":
        targets = targets[:1]
    require(targets, 409, "IQ_VISIT_EMPTY", "本站没有可执行的所选配置")
    items = {x["station_id"]: x for x in data["items"]}
    cache = {}
    selected = [
        snapshot(cx, service, key, items[key]["plan_hash"], cache) for key in targets
    ]
    pre = selected[0]["preflight"]
    require(
        all(
            all(
                s["preflight"][k] == pre[k]
                for k in ("boot_id", "physical_id", "application", "iq_elf")
            )
            for s in selected
        ),
        409,
        "IQ_CONFIRM",
        "本站预检期间板卡状态变化，请重新核验",
    )
    rounds = sum(s["plan"]["capture"]["rounds"] for s in selected)
    size = sum(
        s["plan"]["capture"]["rounds"] * 2 * s["preflight"]["sample_count"]
        for s in selected
    )
    require(
        shutil.disk_usage(service.store.root).free >= size + 64 * 1024 * 1024,
        409,
        "IQ_STORAGE",
        "连续采集的磁盘可用空间不足",
    )
    summary = {
        "station_ids": targets,
        "iqb1_rounds": sum(
            s["plan"]["capture"]["rounds"]
            for s in selected
            if s["preflight"].get("readout") == "iqb1"
        ),
        "iqb1_short_rounds": sum(
            s["plan"]["capture"]["rounds"]
            for s in selected
            if s["preflight"].get("readout") == "iqb1"
            and s["preflight"]["profile"] == iq_uart_blocks.SHORT_PROFILE
        ),
        "rounds": rounds,
        "total_bytes": size,
        "preflight": pre,
        "scope": body.scope,
        "mode": body.mode,
        "visit_hash": body.visit_hash,
    }
    return summary, selected, items


@router.post("/stations/{station_id}/visit/prepare")
def prepare_visit(request: Request, station_id: str, body: VisitPlan):
    service = request.app.state.iq_recording

    def apply(cx, who):
        summary, selected, items = _preview(cx, service, station_id, body)
        token, expires = remember(
            cx,
            service,
            who,
            station_id,
            items[station_id]["plan_version_id"],
            [summary, selected],
        )
        return Change(
            "iq.visit_prepared",
            station_id,
            {**summary, "confirmation_id": token, "expires_at": expires},
        )

    return command(request, body, apply, admin=True)


def _proof(snapshot):
    # Only an acknowledged restore may change boot within a confirmed batch.
    return digest(
        encode({**snapshot, "preflight": {**snapshot["preflight"], "boot_id": None}})
    )


@router.post("/stations/{station_id}/visit/start")
def start_visit(request: Request, station_id: str, body: VisitStart):
    service = request.app.state.iq_recording
    created = False
    run_id = uid()

    def apply(cx, who):
        nonlocal created
        confirmation = confirmation_for(cx, service, who, station_id, body)
        summary, selected, items = _preview(cx, service, station_id, body)
        consume(cx, confirmation, [summary, selected])
        ids = summary["station_ids"]
        visit = {
            "visit_id": uid(),
            "origin": station_id,
            "visit_hash": body.visit_hash,
            "mode": body.mode,
            "scope": body.scope,
            "index": 0,
            "steps": [
                {
                    "station_id": key,
                    "plan_hash": items[key]["plan_hash"],
                    "proof": _proof(s),
                }
                for key, s in zip(ids, selected, strict=True)
            ],
        }
        first = {**selected[0], "visit": visit}
        enqueue(cx, service, who, run_id, items[ids[0]]["plan_hash"], first)
        created = True
        return Change(
            "iq.visit_queued",
            run_id,
            {
                "run_id": run_id,
                "state": "queued",
                "version": 1,
                "visit_id": visit["visit_id"],
                "station_ids": ids,
            },
            202,
        )

    response = command(request, body, apply, admin=True)
    if created:
        service.submit(run_id, session_key(request, session_token(request)))
    return response


@router.post("/stations/{station_id}/visit/stop")
def stop_visit(request: Request, station_id: str, body: VisitStop):
    """A fresh run may have replaced the ID last seen in the browser."""
    service = request.app.state.iq_recording
    key = None

    def apply(cx, _):
        nonlocal key
        row = one(
            cx,
            """SELECT run_id FROM iq_run WHERE state IN ('queued','recording','stopping')
             AND json_extract(snapshot,'$.visit.visit_id')=? AND hub_epoch=?""",
            body.visit_id,
            service.store.epoch,
        )
        require(row, 409, "IQ_DONE", "本次连续采集已结束")
        key = row["run_id"]
        visit = iq_archive.detail(cx, key)["snapshot"]["visit"]
        require(
            station_id == visit["origin"]
            or any(s["station_id"] == station_id for s in visit["steps"]),
            409,
            "IQ_VISIT_CHANGED",
            "请确认要停止的站次",
        )
        iq_archive.update(cx, key, "stopping")
        return Change("iq.visit_stop_requested", key, iq_archive.detail(cx, key))

    response = command(request, body, apply, admin=True)
    if key:
        service.cancel(key)
    return response


def advance(cx, service, run, token, recovery):
    """Called in the same write transaction that releases the previous run."""
    visit = run["snapshot"].get("visit")
    if not visit or visit["index"] + 1 >= len(visit["steps"]):
        return None
    # A failed lookup or reservation must not strand the valid preceding
    # package in 'recording', or leave a half-created successor.
    cx.execute("SAVEPOINT iq_next")
    try:
        return _next(cx, service, run, token, recovery, visit)
    except Exception as exc:
        cx.execute("ROLLBACK TO iq_next")
        if isinstance(exc, Problem):
            recovery["visit_error"] = exc.error["message"]
        else:
            log.exception("IQ handoff failed after %s", run["run_id"])
            recovery["visit_error"] = "下一组核验失败，已停止连续采集"
        return None
    finally:
        cx.execute("RELEASE iq_next")


def _next(cx, service, run, token, recovery, visit):
    index = visit["index"] + 1
    step = visit["steps"][index]
    require(
        not service.stopping.is_set()
        and run["hub_epoch"] == service.store.epoch
        and run["deadline"] > now()
        and one(
            cx,
            """SELECT 1 FROM client_session s JOIN client c USING(client_id)
        JOIN operator o USING(operator_id) WHERE s.token_hash=? AND s.client_id=? AND s.operator_id=?
        AND s.expires_at>? AND c.local AND c.revoked_at IS NULL AND o.active""",
            token,
            run["client_id"],
            run["operator_id"],
            now(),
        ),
        409,
        "IQ_LEASE_LOST",
        "授权已失效，后续配置未启动",
    )
    pre = run["snapshot"]["preflight"]
    boot = pre["boot_id"]
    if pre["application"] == "csi":
        boot = recovery.get("restored_boot_id")
        require(
            recovery.get("recovery") == "confirmed" and boot and boot != pre["boot_id"],
            409,
            "IQ_CONFIRM",
            "缺少已确认的应用恢复证据，后续配置未启动",
        )
    else:
        require(
            recovery.get("recovery") == "not_needed",
            409,
            "IQ_CONFIRM",
            "板卡状态不确定，后续配置未启动",
        )
    current = snapshot(cx, service, step["station_id"], step["plan_hash"])
    require(
        current["preflight"]["boot_id"] == boot and _proof(current) == step["proof"],
        409,
        "IQ_CONFIRM",
        "板卡、计划或站次变化，后续配置未启动",
    )
    key = uid()
    enqueue(
        cx,
        service,
        run,
        key,
        step["plan_hash"],
        {**current, "visit": {**visit, "index": index}},
    )
    emit(cx, "iq.queued", key, 1)
    return key
