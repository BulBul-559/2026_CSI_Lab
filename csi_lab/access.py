import json
import secrets
from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from .http import (
    Body,
    Change,
    Label,
    audit,
    command,
    csrf,
    current_identity,
    find,
    identity,
    local,
    match,
    read,
    require,
    session_key,
    session_token,
)
from .store import digest, emit, now, one, rows, uid

router = APIRouter()


class SignIn(Body):
    code: Label
    name: Label


class Invite(Body):
    kind: Literal["client", "node"]
    name: Label


class Person(Body):
    display_name: Label


class Switch(Body):
    operator_id: Label


TRIAL_SECONDS = 365 * 86400


def create_session(req, cx, name, is_local, seconds):
    person = one(cx, "SELECT * FROM operator WHERE is_default=1")
    client_id, token = uid(), secrets.token_urlsafe(32)
    expiry = now() + seconds * 1000
    cx.execute(
        "INSERT INTO client(client_id,name,local,created_at) VALUES(?,?,?,?)",
        (client_id, name, int(is_local), now()),
    )
    cx.execute(
        "INSERT INTO client_session(token_hash,client_id,operator_id,expires_at) VALUES(?,?,?,?)",
        (session_key(req, token), client_id, person["operator_id"], expiry),
    )
    person["client_id"] = client_id
    audit(
        req,
        cx,
        person,
        "client.trial" if req.app.state.store.open_access else "client.paired",
        client_id,
        1,
    )
    return person, token, expiry


def prepare_trial(req):
    store = req.app.state.store
    if req.cookies.get("lab_trial"):
        with store.transaction() as cx:
            if current_identity(req, cx):
                return None
    with store.transaction(True) as cx:
        _, token, _ = create_session(
            req, cx, "PC-A" if local(req) else "浏览器", local(req), TRIAL_SECONDS
        )
    req.state.trial_token = token
    return token


def login(req, cx, name, is_local):
    person, token, expiry = create_session(req, cx, name, is_local, 86400)
    client_id = person["client_id"]
    res = JSONResponse(
        {
            "client_id": client_id,
            "operator_id": person["operator_id"],
            "display_name": person["display_name"],
            "csrf_token": csrf(req, token),
            "expires_at": expiry,
            "version": 1,
        }
    )
    set_cookie(req, res, "lab_session", token, 86400)
    return res


def set_cookie(req, res, key, token, seconds):
    res.set_cookie(
        key,
        token,
        httponly=True,
        samesite="strict",
        secure=req.url.scheme == "https",
        max_age=seconds,
    )


@router.post("/access/local")
def bootstrap(request: Request, data: SignIn):
    require(not request.app.state.store.open_access, 409, "OPEN_ACCESS", "当前无需登录")
    require(local(request), 403, "WRONG_SCOPE", "仅本机可引导")
    state = request.app.state
    with state.store.transaction(True) as cx:
        require(
            now() < state.bootstrap_until
            and secrets.compare_digest(digest(data.code), state.bootstrap_hash),
            403,
            "PAIRING_REQUIRED",
            "引导码无效或已使用",
        )
        state.bootstrap_hash = ""
        return login(request, cx, data.name, True)


@router.post("/access/invitations")
def invite(request: Request, data: Invite):
    require(not request.app.state.store.open_access, 409, "OPEN_ACCESS", "当前无需配对")
    # This secret is shown only once. It must never enter the command replay log.
    with request.app.state.store.transaction(True) as cx:
        who = identity(request, cx, True, True)
        code = secrets.token_urlsafe(18)
        key = uid()
        expiry = now() + 300000
        cx.execute(
            "INSERT INTO invitation VALUES (?,?,?,?,?,NULL)",
            (key, digest(code), data.kind, data.name, expiry),
        )
        audit(request, cx, who, "invitation.created", key)
        return {"code": code, "expires_at": expiry, "kind": data.kind}


@router.post("/access/pair")
def pair(request: Request, data: SignIn):
    require(not request.app.state.store.open_access, 409, "OPEN_ACCESS", "当前无需配对")
    with request.app.state.store.transaction(True) as cx:
        used = cx.execute(
            """UPDATE invitation SET used_at=? WHERE kind='client' AND code_hash=?
                        AND expires_at>? AND used_at IS NULL""",
            (now(), digest(data.code), now()),
        )
        require(
            used.rowcount == 1, 403, "PAIRING_REQUIRED", "配对码已使用、过期或不匹配"
        )
        return login(request, cx, data.name, False)


@router.get("/access/me")
def me(request: Request):
    with read(request) as (_, who):
        trial = request.app.state.store.open_access
        return {
            **who,
            "open_access": trial,
            "csrf_token": None if trial else csrf(request, session_token(request)),
        }


@router.get("/access/peers")
def peers(request: Request):
    with read(request, True) as (cx, _):
        return {"items": rows(cx, "SELECT * FROM client ORDER BY created_at DESC")}


class Revoke(Body):
    reason: Label


@router.post("/access/peers/{client_id}/revoke")
def revoke(request: Request, client_id: str, data: Revoke):
    def apply(cx, who):
        client = find(cx, "client", client_id)
        match(request, client)
        require(
            not client["revoked_at"] and client_id != who["client_id"],
            409,
            "WRONG_SCOPE",
            "不能撤销本次管理会话或重复撤销",
        )
        cx.execute(
            "UPDATE client SET revoked_at=?,version=version+1 WHERE client_id=?",
            (now(), client_id),
        )
        return Change(
            "client.revoked",
            client_id,
            {
                "client_id": client_id,
                "version": client["version"] + 1,
                "reason": data.reason,
            },
        )

    return command(request, data, apply, admin=True)


@router.get("/operators")
def operators(request: Request):
    with read(request) as (cx, _):
        return {
            "items": rows(
                cx,
                "SELECT * FROM operator WHERE active ORDER BY is_default DESC,operator_id",
            )
        }


@router.post("/operators")
def create(request: Request, data: Person):
    def apply(cx, _):
        key = uid()
        cx.execute(
            "INSERT INTO operator(operator_id,display_name,created_at,updated_at) VALUES(?,?,?,?)",
            (key, data.display_name, now(), now()),
        )
        return Change(
            "operator.created", key, {**find(cx, "operator", key), "id": key}, 201
        )

    return command(request, data, apply, admin=True)


class PersonEdit(Body):
    display_name: Label | None = None
    active: bool | None = None
    is_default: bool | None = None


@router.patch("/operators/{key}")
def edit_person(request: Request, key: str, data: PersonEdit):
    def apply(cx, who):
        old = find(cx, "operator", key)
        match(request, old)
        fields = data.model_dump(exclude_unset=True)
        require(
            fields and None not in fields.values(),
            422,
            "BAD_INPUT",
            "请指定要修改的字段",
        )
        new = old | fields
        require(
            not old["is_default"] or new["is_default"],
            409,
            "DEFAULT_REQUIRED",
            "请先指定另一位默认操作人",
        )
        require(
            new["active"] or not (new["is_default"] or key == who["operator_id"]),
            409,
            "ACTOR_IN_USE",
            "不能停用当前或默认操作人",
        )
        if new["is_default"] and not old["is_default"]:
            previous = one(cx, "SELECT * FROM operator WHERE is_default")
            cx.execute(
                "UPDATE operator SET is_default=0,version=version+1,updated_at=? WHERE is_default",
                (now(),),
            )
            emit(
                cx, "operator.changed", previous["operator_id"], previous["version"] + 1
            )
        cx.execute(
            "UPDATE operator SET display_name=?,active=?,is_default=?,updated_at=?,version=version+1 WHERE operator_id=?",
            (new["display_name"], new["active"], new["is_default"], now(), key),
        )
        return Change("operator.changed", key, find(cx, "operator", key))

    return command(request, data, apply, admin=True)


@router.put("/access/operator")
def switch(request: Request, data: Switch):
    def apply(cx, who):
        match(request, who)
        target = find(cx, "operator", data.operator_id)
        require(target["active"], 409, "ACTOR_CHANGED", "该身份已停用")
        cx.execute(
            "UPDATE client_session SET operator_id=?,version=version+1 WHERE token_hash=?",
            (data.operator_id, session_key(request, session_token(request))),
        )
        # Returning to an earlier operator must not revive an approval from
        # another tab. Invalidate before any later bridge preflight can run.
        cx.execute("DELETE FROM iq_confirmation WHERE client_id=?", (who["client_id"],))
        return Change(
            "client.operator_changed",
            who["client_id"],
            {
                "operator_id": data.operator_id,
                "display_name": target["display_name"],
                "version": who["version"] + 1,
            },
        )

    return command(request, data, apply)


@router.get("/commands/{key}")
def lookup(request: Request, key: str):
    with read(request) as (cx, who):
        row = one(
            cx,
            "SELECT status,reply FROM command WHERE client_id=? AND key=?",
            who["client_id"],
            key,
        )
        require(row, 404, "NOT_FOUND", "当前终端没有这条命令")
        return {"status": row["status"], "reply": json.loads(row["reply"])}


@router.get("/audit")
def history(
    request: Request,
    entity_id: str | None = None,
    operator_id: str | None = None,
    client_id: str | None = None,
    request_id: str | None = None,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    with read(request) as (cx, _):
        where = ["audit_id<?"]
        params = [cursor or "z"]
        for name, value in (
            ("entity_id", entity_id),
            ("operator_id", operator_id),
            ("client_id", client_id),
            ("request_id", request_id),
        ):
            if value:
                where.append(name + "=?")
                params.append(value)
        items = rows(
            cx,
            "SELECT * FROM audit WHERE "
            + " AND ".join(where)
            + " ORDER BY audit_id DESC LIMIT ?",
            *params,
            limit + 1,
        )
        return {
            "items": items[:limit],
            "has_more": len(items) > limit,
            "next_cursor": items[limit - 1]["audit_id"] if len(items) > limit else None,
        }
