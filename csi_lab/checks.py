"""Read-only radio assessment and explicitly authorized, isolated trial sessions."""

import json
import os
import shutil
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import control, wiring
from .capacity import WIRED_TARGET, cache_duration_ms
from .http import Change, Label, Problem, command, find, read, require
from .inventory import directory
from .store import emit, encode, now, one, rows, uid
from .trial import TARGET

router = APIRouter()
FRESH = 15 * 60 * 1000


class Check(control.Open):
    kind: Literal["inspect", "trial"]
    target_count: int = Field(default=100, ge=1, le=WIRED_TARGET)
    confirm_trial: Label | None = None


def assess(cx, store, data):
    items = []

    def add(name, state, reason):
        items.append({"name": name, "state": state, "reason": reason})

    occupied = control.current(cx) or one(
        cx, "SELECT session_id FROM device_check WHERE state='recovering'"
    )
    add(
        "设备占用",
        "warning" if occupied else "pass",
        "正在占用或恢复，仅查看" if occupied else "空闲",
    )
    try:
        profile = control.preset(
            cx, data, store.epoch, default_target=data.target_count
        )
    except Problem as exc:
        add("实际接法", "fail", exc.error["message"])
        add("试发与回读", "skipped", "未试发")
        return {"items": items, "can_trial": False, "error": exc.error}
    add(
        "实际接法",
        "warning" if profile["differences"] else "pass",
        "与预设有差异，继续前需核对"
        if profile["differences"]
        else "角色、接入和桥接可用",
    )
    for role, d in profile["devices"].items():
        info = d.get("info")
        if not d["trial_protocol"]:
            add(role, "unknown", "节点未协商自检协议，请更新 Agent")
        elif not info:
            add(role, "unknown", "板端未上报身份或启动标识，请刷新或更新固件")
        elif not info["idle"]:
            add(role, "fail", "板端仍有操作，等待空闲后重新检查")
        elif d["path"] == "cache" and info["slots"] is None:
            add(role, "warning", "缓存槽数待准备时核对")
        elif d["path"] == "cache" and info["slots"] < TARGET:
            add(role, "fail", "缓存空间无法完成试发")
        else:
            add(role, "pass", f"{d['port']} · 固件 {info['firmware']} · CSI4")
    try:
        free = shutil.disk_usage(store.root).free
        floor = (
            profile["target_count"] * len(profile["config"]["rx"]) * 1024 + 1024 * 1024
        )
        writable = os.access(store.root / "objects", os.W_OK) and os.access(
            store.root / "staging", os.W_OK
        )
        add(
            "Hub 存储",
            "pass" if writable and free >= floor else "fail",
            f"可用 {free // 1048576} MiB"
            if writable and free >= floor
            else "请检查写入权限与剩余空间",
        )
    except OSError:
        add("Hub 存储", "fail", "无法核对存储空间")
    add("试发与回读", "skipped", "未试发")
    return {
        "items": items,
        "profile": profile,
        "trial_target": TARGET,
        "can_trial": not occupied
        and not any(i["state"] in ("unknown", "fail") for i in items),
    }


def view(cx, store, key):
    row = find(cx, "device_check", key)
    report = json.loads(row.pop("report"))
    data = Check.model_validate_json(row.pop("request"))
    if row["state"] in ("passed", "checked"):
        why = None
        if now() - row["finished_at"] > FRESH:
            why = "超过 15 分钟，请重新检查"
        elif one(
            cx,
            "SELECT 1 FROM session WHERE fault IS NOT NULL AND ended_at>?",
            row["finished_at"],
        ):
            why = "后续会话异常，请重新检查"
        else:
            try:
                current = control.preset(
                    cx, data, store.epoch, default_target=data.target_count
                )
                if current["fingerprint"] != row["fingerprint"]:
                    why = "接法、配置、实例或板端启动状态已变"
            except Problem as exc:
                why = exc.error["message"]
        if why:
            row.update(state="expired", invalid_reason=why)
            report["can_trial"] = False
    if row["state"] != "checked" or control.current(cx):
        report["can_trial"] = False
    return {**row, **report}


@router.get("/checks/{key}")
def get_check(request: Request, key: str):
    with read(request) as (cx, _):
        return view(cx, request.app.state.store, key)


@router.post("/checks")
def create(request: Request, data: Check):
    store = request.app.state.store

    def apply(cx, who):
        key = uid()
        report = assess(cx, store, data)
        profile = report.get("profile", {})
        fingerprint = profile.get("fingerprint")
        sid = None
        state = (
            "blocked"
            if any(i["state"] == "fail" for i in report["items"])
            else "checked"
        )
        if data.kind == "trial":
            require(
                data.confirm_trial and data.confirm_trial == fingerprint,
                409,
                "CONFIRM_TRIAL",
                "请核对最新检查结果并单独确认试发范围",
            )
            require(
                report["can_trial"],
                409,
                "TRIAL_UNAVAILABLE",
                "请先解决占用、能力或存储问题",
                items=report["items"],
            )
            wiring.confirm(profile, data)
            sid = control.reserve(cx, who, store.epoch, data, profile, trial=True)
            state = "preparing"
            report["items"][-1].update(state="running", reason="准备并核对所有接收端")
            control.queue(
                cx,
                find(cx, "session", sid),
                "trial_prepare",
                required_slots=profile["target_count"],
            )
        cx.execute(
            """INSERT INTO device_check(device_check_id,session_id,kind,state,fingerprint,request,report,operator_id,created_at,finished_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                sid,
                data.kind,
                state,
                fingerprint,
                data.model_dump_json(),
                encode(report),
                who["operator_id"],
                now(),
                None if sid else now(),
            ),
        )
        return Change("check." + state, key, view(cx, store, key), 202 if sid else 201)

    return command(request, data, apply)


def save(cx, row, report, state, reason, finished=False):
    item = report["items"][-1]
    item.update(
        state={"passed": "pass", "failed": "fail", "recovering": "warning"}.get(
            state, "running"
        ),
        reason=reason,
    )
    cx.execute(
        """UPDATE device_check SET state=?,report=?,version=version+1,finished_at=? WHERE device_check_id=?""",
        (state, encode(report), now() if finished else None, row["device_check_id"]),
    )
    emit(cx, "check." + state, row["device_check_id"], row["version"] + 1)


def recover_released(cx, epoch):
    """A missing stop ACK can only be replaced by fresh idle proof from all boards."""
    for row in rows(cx, "SELECT * FROM device_check WHERE state='recovering'"):
        report = json.loads(row["report"])
        expected = {
            b["info"]["physical_id"] for b in report["profile"]["devices"].values()
        }
        idle = {
            b["info"]["physical_id"]
            for n in directory(cx, epoch)
            if n["online"] and (n["scanned_at"] or 0) > row["finished_at"]
            for b in n["devices"]
            if b.get("info") and b["info"]["idle"] and not b.get("identity_conflict")
        }
        if expected <= idle:
            save(
                cx,
                row,
                report,
                "failed",
                "试发中断，重新检测已确认空闲，请重新自检",
                True,
            )


def results(profile, commands):
    lanes = {}
    for c in commands:
        evidence = json.loads(c["result"])["evidence"]
        required = set(json.loads(c["payload"])["assigned_items"])
        data = evidence["lanes"]
        if set(data) != required or set(lanes) & required:
            raise ValueError("试发角色与实际接法不一致")
        lanes.update(data)
    if set(lanes) != set(profile["devices"]) - {"tx"}:
        raise ValueError("试发接收端不全")
    pairs = []
    stamps = {}
    summary = {}
    for role, lane in lanes.items():
        events = lane["events"]
        if (
            not isinstance(events, list)
            or len(events) > 2048
            or lane["crc_errors"] != 0
            or lane["received"] != len(events) + lane["excluded"]
            or lane["excluded"] < 0
        ):
            raise ValueError(f"{role} 试发 CRC 或实收计数异常")
        for seq, stamp in events:
            if (
                not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in (seq, stamp))
                or stamps.setdefault(seq, stamp) != stamp
            ):
                raise ValueError("试发序号或时间戳冲突")
        keys = {tuple(e) for e in events}
        if len(keys) != len(events):
            raise ValueError("试发事件重复")
        pairs.append(keys)
        summary[role] = {
            **{k: lane[k] for k in ("received", "crc_errors", "excluded")},
            "valid": len(keys),
        }
    return {"lanes": summary, "matched": len(set.intersection(*pairs))}


def step(cx, s, row, close):
    sid = s["session_id"]
    report = json.loads(row["report"])
    state = row["state"]
    kind = {
        "preparing": "trial_prepare",
        "sending": "trial_tx",
        "draining": "trial_drain",
        "stopping": "trial_stop",
    }[state]
    batch = rows(
        cx,
        "SELECT * FROM node_command WHERE session_id=? AND type=? AND state!='void'",
        sid,
        kind,
    )
    reason = ""
    for c in batch:
        if c["state"] == "queued" and c["deadline"] < now():
            reason = "节点未在时限内确认 " + kind
        if c["result"]:
            answer = json.loads(c["result"])
            if not answer["ok"]:
                reason = answer.get("error") or "节点执行失败"
    complete = batch and all(c["state"] == "ack" for c in batch)
    if state == "stopping":
        if not complete and not any(
            c["state"] == "queued" and c["deadline"] < now() for c in batch
        ):
            return
        error = report.get("failure")
        close(cx, s, reason or error)
        if reason:
            save(
                cx,
                row,
                report,
                "recovering",
                "正在恢复，等待所有板卡空闲回执。" + reason,
                True,
            )
        else:
            save(
                cx,
                row,
                report,
                "failed" if error else "passed",
                error or f"已配对 {report['matched']} 个事件，清场完成",
                True,
            )
        return
    if control.unavailable(cx, sid) or now() > s["lease_until"]:
        reason = "节点失联或试发超时"
    if not reason:
        if not complete:
            return
        if state == "preparing":
            report["prepared"] = {
                c["node_id"]: json.loads(c["result"])["evidence"]["boards"]
                for c in batch
            }
            control.queue(cx, s, "trial_tx", stage="transmit", ttl=6000)
            save(cx, row, report, "sending", "全部接收端已准备，正在试发")
            return
        if state == "sending":
            period = report["profile"]["config"]["period_us"]
            if now() - batch[0]["answered_at"] < cache_duration_ms(
                TARGET, period, TARGET + 8
            ):
                return
            control.queue(cx, s, "trial_drain", ttl=25000)
            save(cx, row, report, "draining", "回读并检查同包、序号、制式和 CRC")
            return
        try:
            report.update(results(report["profile"], batch))
            if report["matched"] < TARGET:
                reason = f"有效事件不足 {report['matched']} / {TARGET}"
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            reason = f"试发回执异常。{exc}"
    if reason:
        report["failure"] = reason
    control.void(cx, s)
    control.queue(cx, s, "trial_stop", ttl=8000)
    cx.execute(
        "UPDATE session SET state='stopping',version=version+1 WHERE session_id=?",
        (sid,),
    )
    save(cx, row, report, "stopping", "正在停发并核对所有设备已释放")
