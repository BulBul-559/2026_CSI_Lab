"""Expected wiring is a comparison, never an inventory claim or route override."""

import json
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from .http import Body, Change, Label, command, find, match, read, require
from .store import digest, emit, encode, now, one, rows, uid

router = APIRouter()
FRESH = 15 * 60 * 1000


class Rule(Body):
    role: Label
    device_id: Label | None = None
    node_id: Label | None = None
    path: Literal["usb", "ethernet", "air", "cache"] | None = None


class Wiring(Body):
    name: Label
    rules: list[Rule] = Field(min_length=1, max_length=3)


def unpack(row):
    return {**row, "rules": json.loads(row["rules"])}


@router.get("/wiring")
def listing(request: Request):
    with read(request) as (cx, _):
        return {
            "items": [
                unpack(r)
                for r in rows(
                    cx, "SELECT * FROM wiring ORDER BY updated_at DESC, wiring_id"
                )
            ]
        }


def save(request, data, key=None):
    def apply(cx, who):
        roles = set()
        for rule in data.rules:
            require(
                rule.role not in roles
                and (rule.device_id or rule.path or rule.node_id),
                422,
                "BAD_WIRING",
                "角色不能重复，至少填写一个接法条件",
            )
            roles.add(rule.role)
            if rule.device_id:
                find(cx, "device", rule.device_id)
            if rule.node_id:
                find(cx, "node", rule.node_id)
            require(
                rule.path
                in (
                    (None, "usb", "ethernet", "air")
                    if rule.role == "tx"
                    else (None, "usb", "cache")
                ),
                422,
                "BAD_WIRING",
                "期望接口不支持该角色",
            )
        rules = encode([r.model_dump(exclude_none=True) for r in data.rules])
        ref = key or uid()
        if key:
            match(request, find(cx, "wiring", key))
            cx.execute(
                "UPDATE wiring SET name=?,rules=?,version=version+1,updated_at=? WHERE wiring_id=?",
                (data.name, rules, now(), key),
            )
        else:
            cx.execute(
                "INSERT INTO wiring(wiring_id,name,rules,updated_at) VALUES(?,?,?,?)",
                (ref, data.name, rules, now()),
            )
        return Change(
            "wiring.saved", ref, unpack(find(cx, "wiring", ref)), 200 if key else 201
        )

    return command(request, data, apply)


@router.post("/wiring")
def create(request: Request, data: Wiring):
    return save(request, data)


@router.put("/wiring/{key}")
def update(request: Request, key: str, data: Wiring):
    return save(request, data, key)


def compare(cx, data, epoch, profile):
    wiring = unpack(find(cx, "wiring", data.wiring_id)) if data.wiring_id else None
    changes = []
    for rule in wiring["rules"] if wiring else []:
        role = rule["role"]
        actual = profile["devices"].get(role, {})
        for field, expected in rule.items():
            if field != "role" and actual.get(field) != expected:
                changes.append(
                    {
                        "role": role,
                        "field": field,
                        "expected": expected,
                        "actual": actual.get(field),
                    }
                )
    fingerprint = digest(
        encode([epoch, profile["config_hash"], data.task_id, data.task_version, wiring])
    )
    return {
        **profile,
        "differences": changes,
        "fingerprint": fingerprint,
        "wiring": wiring,
    }


def inspection_key(key, who, fingerprint):
    # A path alone is reproducible by /sessions/preflight. A trial additionally
    # requires a particular completed inspection by this operator and client.
    return digest(encode([key, who["operator_id"], who["client_id"], fingerprint]))


def expired(cx, finished_at):
    if now() - finished_at > FRESH:
        return "超过 15 分钟，请重新检查"
    if one(
        cx,
        "SELECT 1 FROM session WHERE fault IS NOT NULL AND ended_at>?",
        finished_at,
    ):
        return "后续会话异常，请重新检查"
    return None


def confirm(cx, who, profile, data, *, trial=False):
    path = profile["fingerprint"]
    confirmation = data.confirmed_path
    if trial or (confirmation and confirmation != path):
        token = data.confirm_trial if trial else confirmation
        row = one(
            cx,
            """SELECT device_check_id,version,finished_at,report FROM device_check
            WHERE kind='inspect' AND state='checked' AND fingerprint=? AND operator_id=?""",
            token,
            who["operator_id"],
        )
        require(
            row
            and token == inspection_key(row["device_check_id"], who, path)
            and not expired(cx, row["finished_at"])
            and (not trial or json.loads(row["report"])["can_trial"]),
            409,
            "CONFIRM_TRIAL" if trial else "PATH_CHANGED",
            "请重新检查当前接法，并由本次检查的操作人确认",
        )
        if confirmation == token:
            confirmation = path
        if trial:
            # The claim, reservation and command are committed together. An
            # idempotent retry replays the original result at the HTTP layer.
            cx.execute(
                """UPDATE device_check SET state='expired',invalid_reason='已用于试发，请重新检查',
                version=version+1 WHERE device_check_id=?""",
                (row["device_check_id"],),
            )
            emit(cx, "check.expired", row["device_check_id"], row["version"] + 1)
    require(
        not confirmation or confirmation == path,
        409,
        "PATH_CHANGED",
        "接法、节点实例或设备启动状态已变，请重新检查",
    )
    require(
        not profile["differences"] or confirmation == path,
        409,
        "CONFIRM_PATH",
        "请核对差异后确认按当前接法继续",
        differences=profile["differences"],
    )
