"""Shared browser command boundary. Mutations, audit and replay are atomic."""

import hashlib
import hmac
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from .store import digest, emit, encode, now, one, uid

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Problem(Exception):
    def __init__(self, status, code, message, **details):
        self.status = status
        self.error = {
            "code": code,
            "message": message,
            "details": details,
            "retryable": status == 503,
        }


def require(condition, status, code, message, **details):
    if not condition:
        raise Problem(status, code, message, **details)


_VISIBLE = frozenset(
    [
        "project",
        "scene_version",
        "job",
        "task",
        "plan_version",
        "station",
        "run",
        "package",
        "item",
        "location",
        "tx_site",
        "dataset",
        "queue",
        "quality",
        "release",
    ]
)


def find(cx, table, identifier):
    name = "visible_" + table if table in _VISIBLE else table
    row = one(cx, f"SELECT * FROM {name} WHERE {table}_id=?", identifier)
    require(row, 404, "NOT_FOUND", "找不到对应记录", entity=table)
    return row


def match(request, obj):
    tag = request.headers.get("if-match")
    require(tag, 428, "VERSION_REQUIRED", "请提供当前版本")
    require(
        tag == f'"{obj["version"]}"',
        412,
        "VERSION_CONFLICT",
        "记录已更新，请刷新",
        version=obj["version"],
    )


def csrf(request, token):
    return hmac.new(
        request.app.state.secret, token.encode(), hashlib.sha256
    ).hexdigest()


def local(request):
    return (
        request.client
        and request.client.host in {"127.0.0.1", "::1"}
        and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
    )


def session_token(request):
    if request.app.state.store.open_access:
        return getattr(request.state, "trial_token", None) or request.cookies.get(
            "lab_trial", ""
        )
    return request.cookies.get("lab_session", "")


def session_key(request, token):
    # An automatically assigned trial identity must never grant paired access.
    return ("trial:" if request.app.state.store.open_access else "") + digest(token)


def current_identity(request, cx):
    return one(
        cx,
        """SELECT s.client_id,s.operator_id,s.version,s.expires_at,o.display_name,c.local
        FROM client_session s JOIN client c USING(client_id) JOIN operator o USING(operator_id)
        WHERE token_hash=? AND expires_at>? AND c.revoked_at IS NULL AND o.active""",
        session_key(request, session_token(request)),
        now(),
    )


def identity(request, cx, admin=False, write=False):
    who = current_identity(request, cx)
    require(who, 401, "SESSION_EXPIRED", "请重新配对")
    require(
        not admin or (local(request) and who["local"]),
        403,
        "WRONG_SCOPE",
        "仅 PC-A 本机管理入口可用",
    )
    if write and not request.app.state.store.open_access:
        require(
            hmac.compare_digest(
                request.headers.get("x-csrf-token", "").encode(),
                csrf(request, session_token(request)).encode(),
            ),
            403,
            "WRONG_SCOPE",
            "会话校验失败",
        )
    if write and (
        not request.app.state.store.open_access or "x-operator-id" in request.headers
    ):
        require(
            request.headers.get("x-operator-id") == who["operator_id"],
            409,
            "ACTOR_CHANGED",
            "操作人已更改",
        )
    return who


@contextmanager
def read(request, admin=False):
    with request.app.state.store.transaction() as cx:
        yield cx, identity(request, cx, admin)


@dataclass
class Change:
    kind: str
    entity_id: str
    body: dict
    status: int = 200


def response(request: Request, body, status=200):
    res = JSONResponse(body, status_code=status)
    if "version" in body:
        res.headers["ETag"] = f'"{body["version"]}"'
    if status == 201:
        res.headers["Location"] = body.get(
            "url", request.url.path + "/" + body.get("id", "")
        )
    return res


def audit(request, cx, who, action, entity, version=None):
    cx.execute(
        "INSERT INTO audit VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            uid(),
            now(),
            who["operator_id"],
            who["display_name"],
            who["client_id"],
            action,
            entity,
            version,
            request.state.request_id,
            "ok",
        ),
    )


def command(request: Request, body, apply, *, admin=False):
    key = request.headers.get("idempotency-key", "")
    require(
        re.fullmatch("[a-zA-Z0-9_.:-]{1,128}", key),
        400,
        "BAD_INPUT",
        "需要 Idempotency-Key",
    )
    with request.app.state.store.transaction(write=True) as cx:
        who = identity(request, cx, admin, write=True)
        fingerprint = digest(
            encode(
                [
                    request.method,
                    request.url.path,
                    who["operator_id"],
                    request.headers.get("if-match"),
                    body.model_dump(mode="json", exclude_unset=True),
                ]
            )
        )
        record = one(
            cx,
            "SELECT * FROM command WHERE client_id=? AND key=?",
            who["client_id"],
            key,
        )
        if record:
            require(
                record["request_hash"] == fingerprint,
                409,
                "KEY_REUSED",
                "该命令键已经用于其他请求",
            )
            reply = response(request, json.loads(record["reply"]), record["status"])
            reply.headers["Idempotency-Replayed"] = "true"
            return reply
        change = apply(cx, who)
        version = change.body.get("version")
        audit(request, cx, who, change.kind, change.entity_id, version)
        emit(cx, change.kind, change.entity_id, version)
        cx.execute(
            "INSERT INTO command VALUES (?,?,?,?,?,?)",
            (
                who["client_id"],
                key,
                fingerprint,
                change.status,
                encode(change.body),
                now(),
            ),
        )
        return response(request, change.body, change.status)
