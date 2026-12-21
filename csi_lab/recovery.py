"""Reversible, version-bound recycle operations. Only purge may remove physical rows."""

import hmac
import json

from fastapi import APIRouter, Query, Request
from pydantic import Field

from . import removal
from .http import Body, Change, Label, command, csrf, find, match, read, require
from .management import ALIASES, FIELDS, JOINS, LEVELS, Kind
from .store import encode, now, one, rows, uid

router = APIRouter()
KEEP_MS = 30 * 86400000
PREVIEW_MS = 5 * 60000
MEMBERS = """WITH members(kind,id) AS MATERIALIZED
 (SELECT k.key,v.value FROM json_each(?) k, json_each(k.value) v) """
OWNERS = ("project", "scene_version", "package", "item")


def origin(cx, kind, key):
    level = LEVELS.index(kind)
    # Keep the parent chain even when the affected rows are hidden.
    tables = " ".join(JOINS[: level + 1]).replace("visible_", "")
    columns = ",".join(FIELDS[: level + 1])
    row = one(
        cx,
        f"SELECT {columns} FROM {tables} WHERE {ALIASES[level]}.{kind[:-1]}_id=?",
        key,
    )
    require(row, 409, "PARENT_CHANGED", "找不到原父级，请核对来源")
    return {**row, kind[:-1] + "_id": key}


def capacity(cx, ids):
    return one(
        cx,
        MEMBERS
        + """
      , affected AS (
        SELECT u.asset_id,count(*) n FROM members m JOIN asset_usage u ON
        u.owner_type=m.kind AND u.owner_id=m.id GROUP BY u.asset_id
      ), sizes AS (
        SELECT a.size_bytes, n=(SELECT count(*) FROM asset_usage x WHERE x.asset_id=a.asset_id) exclusive
        FROM affected JOIN asset a USING(asset_id)
      ) SELECT count(*) files,count(*) FILTER(WHERE NOT exclusive) shared_files,
      coalesce(sum(size_bytes) FILTER(WHERE exclusive),0) exclusive_bytes FROM sizes""",
        encode({k: ids[k] for k in OWNERS}),
    )


def inspect(cx, kind, key, batch=None):
    plan = removal.Plan(cx, kind, key)
    plan.restore_blocked = plan.blocked
    chain = origin(cx, kind, key)
    ids = encode(plan.ids)
    parents = {
        k: [chain[k + "_id"]]
        for k in ("project", "job", "task", "package")
        if k + "_id" in chain
    }
    protected = one(
        cx,
        MEMBERS
        + """ SELECT p.* FROM members m JOIN data_protection p
      ON p.kind=m.kind AND p.entity_id=m.id LIMIT 1""",
        encode({**plan.ids, **{k: v for k, v in parents.items() if not plan.ids[k]}}),
    )
    related = one(
        cx,
        MEMBERS
        + """SELECT h.recycle_id FROM members m JOIN hidden h ON h.kind=m.kind AND h.entity_id=m.id
        WHERE h.recycle_id IS NOT ? LIMIT 1""",
        ids,
        batch and batch["recycle_id"],
    )
    if protected:
        plan.blocked = f"受保护的 {protected['kind']} / {protected['entity_id']} · {protected['reason']}。请先核对保护来源"
    if related:
        plan.blocked = f"有关联记录已回收，请先恢复批次 {related['recycle_id']}"
    if batch:
        stored = rows(
            cx,
            "SELECT kind,entity_id FROM hidden WHERE recycle_id=?",
            batch["recycle_id"],
        )
        actual = {(k, x) for k, vals in plan.ids.items() for x in vals}
        original = {(r["kind"], r["entity_id"]) for r in stored}
        require(
            original <= actual,
            409,
            "SOURCE_CHANGED",
            "原记录或父级关系发生变化，请核对来源",
        )
        if actual - original:
            plan.blocked = "已新增关联引用，请恢复并重新预检"
    if one(
        cx,
        """SELECT 1 FROM quality_work q JOIN work w USING(work_id)
             WHERE w.state IN ('running','queued') AND q.quality_id IN (SELECT value FROM json_each(?))""",
        encode(plan.ids["quality"]),
    ):
        plan.blocked = "关联质检仍在进行，请稍后重试"
    plan.summary.update(
        **capacity(cx, plan.ids),
        origin=chain,
        blocked=plan.blocked,
        version=plan.root["version"],
        affected_drafts=list(plan.updated),
        releases=plan.ids["release"],
        protected_by=protected,
        queues=plan.ids["queue"],
    )
    return plan


def proof(request, who, plan, expiry, batch=None):
    binding = [
        who["client_id"],
        who["operator_id"],
        expiry,
        plan.signature,
        [batch["recycle_id"], batch["version"]] if batch else "recycle",
    ]
    return str(expiry) + "." + csrf(request, encode(binding))


def preview(request, who, plan, batch=None):
    return {
        **plan.summary,
        "token": proof(request, who, plan, now() + PREVIEW_MS, batch),
    }


def check(request, who, plan, token, batch=None):
    require(not plan.blocked, 409, "IN_USE", plan.blocked)
    stamp = token.partition(".")[0]
    require(
        stamp.isascii()
        and stamp.isdecimal()
        and len(stamp) <= 16
        and now() < int(stamp)
        and hmac.compare_digest(
            token.encode(), proof(request, who, plan, int(stamp), batch).encode()
        ),
        409,
        "IMPACT_CHANGED",
        "预检已过期或范围已变，请重新核对",
    )


@router.get("/manage/{kind}/{key}/impact")
def impact(request: Request, kind: Kind, key: str):
    with read(request) as (cx, who):
        find(cx, kind[:-1], key)
        return preview(request, who, inspect(cx, kind, key))


@router.delete("/manage/{kind}/{key}")
def retired(kind: Kind, key: str):
    require(False, 409, "RECYCLE_REQUIRED", "直接删除已停用，请刷新页面并使用回收站")


class Confirm(Body):
    token: Label
    reason: Label


class Protection(Body):
    reason: str = Field(max_length=160)


@router.post("/manage/{kind}/{key}/protection")
def protect(request: Request, kind: Kind, key: str, data: Protection):
    def apply(cx, who):
        obj = find(cx, kind[:-1], key)
        match(request, obj)
        table = kind[:-1]
        if table == "item":
            table = "package"
            target = obj["package_id"]
        else:
            target = key
        if data.reason.strip():
            cx.execute(
                "INSERT OR REPLACE INTO data_protection VALUES(?,?,?,?,?)",
                (table, target, data.reason.strip(), who["operator_id"], now()),
            )
        else:
            cx.execute(
                "DELETE FROM data_protection WHERE kind=? AND entity_id=?",
                (table, target),
            )
        cx.execute(
            f"UPDATE {table} SET version=version+1 WHERE {table}_id=?", (target,)
        )
        if table == "package":
            # Each lane exposes the same protection with its own If-Match version.
            cx.execute(
                "UPDATE item SET version=version+1 WHERE package_id=?", (target,)
            )
        return Change(
            "data.protection",
            target,
            {"id": target, "protected": bool(data.reason.strip())},
        )

    return command(request, data, apply)


def invalidate(cx, plan):
    # Leave selections intact. Changing versions invalidates old previews and validation hashes.
    cx.execute(
        """UPDATE dataset SET version=version+1,updated_at=? WHERE dataset_id IN
        (SELECT value FROM json_each(?))""",
        (now(), encode(list(plan.updated) + plan.ids["dataset"])),
    )
    if plan.kind in ("packages", "items"):
        cx.execute(
            "UPDATE station SET version=version+1,updated_at=? WHERE station_id=?",
            (now(), plan.station["station_id"]),
        )
    for tab in ("queue", "project", "job", "task", "package", "item"):
        if plan.ids[tab]:
            cx.execute(
                f"UPDATE {tab} SET version=version+1 WHERE {tab}_id IN (SELECT value FROM json_each(?))",
                (encode(plan.ids[tab]),),
            )


def store_plan(cx, who, plan, reason):
    key = uid()
    stamp = now()
    cx.execute(
        """INSERT INTO recycle(recycle_id,kind,entity_id,origin,summary,reason,operator_id,created_at,expires_at,state)
        VALUES(?,?,?,?,?,?,?,?,?,'stored')""",
        (
            key,
            plan.kind,
            plan.key,
            encode(plan.summary["origin"]),
            encode(plan.summary),
            reason,
            who["operator_id"],
            stamp,
            stamp + KEEP_MS,
        ),
    )
    cx.execute(
        MEMBERS + "INSERT INTO hidden SELECT kind,id,? FROM members",
        (encode(plan.ids), key),
    )
    invalidate(cx, plan)
    return {
        "recycle_id": key,
        "version": 1,
        "expires_at": stamp + KEEP_MS,
        "summary": plan.summary,
    }


@router.post("/manage/{kind}/{key}/recycle")
def move(request: Request, kind: Kind, key: str, data: Confirm):
    def apply(cx, who):
        obj = find(cx, kind[:-1], key)
        match(request, obj)
        plan = inspect(cx, kind, key)
        check(request, who, plan, data.token)
        result = store_plan(cx, who, plan, data.reason)
        return Change("data.recycled", result["recycle_id"], result)

    return command(request, data, apply)


@router.get("/recycle")
def listing(
    request: Request, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=200)
):
    with read(request) as (cx, _):
        data = rows(
            cx,
            """SELECT r.*,o.display_name FROM recycle r JOIN operator o USING(operator_id)
            WHERE r.state='stored' ORDER BY created_at DESC,recycle_id DESC LIMIT ? OFFSET ?""",
            limit,
            offset,
        )
        for row in data:
            for name in ("origin", "summary"):
                row[name] = json.loads(row[name])
            row["eligible"] = not row["retained"] and row["expires_at"] <= now()
        return {
            "items": data,
            "total": one(cx, "SELECT count(*) n FROM recycle WHERE state='stored'")[
                "n"
            ],
        }


def stored(cx, key):
    batch = find(cx, "recycle", key)
    require(batch["state"] == "stored", 409, "RESOLVED", "该批次已处理")
    return batch


class Retain(Body):
    retained: bool


@router.post("/recycle/{key}/retain")
def retain(request: Request, key: str, data: Retain):
    def apply(cx, who):
        batch = stored(cx, key)
        match(request, batch)
        cx.execute(
            "UPDATE recycle SET retained=?,version=version+1 WHERE recycle_id=?",
            (data.retained, key),
        )
        return Change(
            "recycle.retained",
            key,
            {"retained": data.retained, "version": batch["version"] + 1},
        )

    return command(request, data, apply)


def resolve(cx, batch, who, state):
    key = batch["recycle_id"]
    cx.execute("DELETE FROM hidden WHERE recycle_id=?", (key,))
    cx.execute(
        "UPDATE recycle SET state=?,resolved_at=?,resolved_by=?,version=version+1 WHERE recycle_id=?",
        (state, now(), who["operator_id"], key),
    )
    return Change(
        "recycle." + state, key, {"state": state, "version": batch["version"] + 1}
    )


@router.post("/recycle/{key}/restore")
def restore(request: Request, key: str, data: Body):
    def apply(cx, who):
        batch = stored(cx, key)
        match(request, batch)
        plan = inspect(cx, batch["kind"], batch["entity_id"], batch)
        require(not plan.restore_blocked, 409, "IN_USE", plan.restore_blocked)
        chain = json.loads(batch["origin"])
        require(
            all(
                plan.summary["origin"].get(k) == v
                for k, v in chain.items()
                if k.endswith("_id")
            ),
            409,
            "PARENT_CHANGED",
            "原父级或计划已变更",
        )
        # Constraints remain enforced on the original rows even while hidden.
        invalidate(cx, plan)
        return resolve(cx, batch, who, "restored")

    return command(request, data, apply)


def purge_plan(cx, batch):
    require(
        not batch["retained"] and batch["expires_at"] <= now(),
        409,
        "NOT_DUE",
        "仍在保留期或已设为长期保留",
    )
    return inspect(cx, batch["kind"], batch["entity_id"], batch)


@router.get("/recycle/{key}/impact")
def purge_preview(request: Request, key: str):
    with read(request) as (cx, who):
        batch = stored(cx, key)
        return preview(request, who, purge_plan(cx, batch), batch)


class Purge(Body):
    token: Label
    confirm: Label


@router.post("/recycle/{key}/purge")
def purge(request: Request, key: str, data: Purge):
    def apply(cx, who):
        batch = stored(cx, key)
        match(request, batch)
        require(data.confirm == "永久清除", 422, "CONFIRM", "请明确确认永久清除")
        plan = purge_plan(cx, batch)
        check(request, who, plan, data.token, batch)
        plan.execute(cx)
        return resolve(cx, batch, who, "purged")

    result = command(request, data, apply)
    removal.cleanup(request.app.state.store, request.app.state.library)
    return result
