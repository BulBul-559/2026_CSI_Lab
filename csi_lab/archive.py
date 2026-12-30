"""Immutable uploads and all-receiver sealing. Caller authenticates Node before binding."""

import hashlib
import json
from dataclasses import dataclass

from pydantic import Field

from . import objects, processing, tracing
from .frames import index_events, unpack
from .http import Body, Label, Problem, find, require
from .recording import active_run, progress
from .store import emit, encode, now, one, rows, uid


@dataclass(frozen=True)
class Binding:
    node_id: str
    node_instance_id: str
    hub_epoch: str
    session_id: str
    generation: int
    frame_epoch: int
    package_id: str


class End(Body):
    chunk_count: int = Field(ge=0)
    record_count: int = Field(ge=0)
    last_seq: int | None
    last_tx_us: int | None
    crc_errors: int = Field(ge=0)
    drops: int = Field(ge=0)
    end_reason: Label
    cache_count: int | None = Field(default=None, ge=0)


def lane(cx, item_id, context):
    row = one(
        cx,
        """SELECT i.*,p.status,r.run_id,r.state,r.intent,r.frame_epoch,r.session_id,s.config,
        s.generation,s.hub_epoch,d.node_id,d.node_instance_id,d.path,e.summary
        FROM item i JOIN package p USING(package_id) JOIN run r USING(run_id)
        JOIN session s USING(session_id) JOIN session_device d ON d.session_id=s.session_id AND d.device_id=i.device_id AND d.role=i.role
        JOIN node n ON n.node_id=d.node_id AND n.node_instance_id=d.node_instance_id AND n.revoked_at IS NULL
        LEFT JOIN item_end e USING(item_id) WHERE i.item_id=?""",
        item_id,
    )
    require(
        row and all(row[k] == v for k, v in vars(context).items()),
        403,
        "WRONG_SCOPE",
        "节点或录制代次不匹配",
    )
    return row


def ack(row):
    return {
        "item_id": row["item_id"],
        "next_chunk_no": row["chunk_count"],
        "next_source_index": row["record_count"],
        "committed_records": row["record_count"],
        "sealed": bool(row["summary"]) or row["status"] != "collecting",
    }


def writable(row):
    require(
        row["state"] in {"recording", "draining"}
        and not row["summary"]
        and row["status"] == "collecting",
        409,
        "RUN_CLOSED",
        "该路已关闭",
    )


def conflict(cx, row):
    if row["state"] in {"recording", "draining"} and not row["intent"]:
        progress(
            cx,
            row["run_id"],
            {"recording", "draining"},
            "draining",
            intent="failed",
            failure="CHUNK_CONFLICT",
        )


def receive(store, context, item_id, no, content, checksum):
    require(
        no >= 0 and hashlib.sha256(content).hexdigest() == checksum,
        422,
        "BAD_CHUNK",
        "块号或摘要不符",
    )
    try:
        frames = unpack(content)
    except ValueError as exc:
        raise Problem(422, "BAD_CHUNK", str(exc)) from exc
    with store.transaction() as cx:
        row = lane(cx, item_id, context)
        if no >= row["chunk_count"]:
            writable(row)
            require(
                no == row["chunk_count"]
                and frames[0].source_index == row["record_count"],
                409,
                "CHUNK_GAP",
                "未按序提交",
                **ack(row),
            )
    obj = objects.install(store, content, "application/vnd.csi.csb1")
    with store.transaction(True) as cx:
        row = lane(cx, item_id, context)
        previous = one(
            cx,
            "SELECT sha256 FROM chunk JOIN asset USING(asset_id) WHERE item_id=? AND chunk_no=?",
            item_id,
            no,
        )
        if previous:
            if previous["sha256"] == checksum:
                return ack(row)
            conflict(cx, row)
        else:
            writable(row)
            require(
                no == row["chunk_count"]
                and frames[0].source_index == row["record_count"],
                409,
                "CHUNK_GAP",
                "未按序提交",
                **ack(row),
            )
            asset = objects.register(cx, obj, "item", item_id, "csb1")
            if no == 0:
                tracing.lane(cx, item_id, first=True)
            last = frames[-1]
            cx.execute(
                "INSERT INTO chunk VALUES(?,?,?,?,?,?,?,?)",
                (
                    item_id,
                    no,
                    row["record_count"],
                    len(frames),
                    last.seq,
                    last.tx_us,
                    asset,
                    now(),
                ),
            )
            cx.execute(
                "UPDATE item SET record_count=record_count+?,chunk_count=chunk_count+1 WHERE item_id=?",
                (len(frames), item_id),
            )
            config = json.loads(row["config"])
            cx.executemany(
                "INSERT OR IGNORE INTO receipt VALUES(?,?,?,?)",
                [
                    (context.package_id, f.seq, f.tx_us, item_id)
                    for f in frames
                    if not f.invalid
                    and f.ch == config["channel"]
                    and f.fmt == config["fmt"]
                    and f.secondary == config["secondary"]
                    and len(f.qi) in (config["length"], config["length"] + 2)
                ],
            )
            cx.execute(
                """UPDATE package SET matched=(SELECT count(*) FROM (
                SELECT 1 FROM receipt WHERE package_id=? GROUP BY seq,tx_us HAVING count(*)=?))
                WHERE package_id=?""",
                (context.package_id, len(config["rx"]), context.package_id),
            )
            return ack(lane(cx, item_id, context))
    raise Problem(409, "CHUNK_CONFLICT", "已入库的同号块内容不同")


def finish(store, context, item_id, data: End):
    summary = encode(data.model_dump())
    with store.transaction(True) as cx:
        row = lane(cx, item_id, context)
        if row["summary"]:
            if row["summary"] == summary:
                return ack(row)
            conflict(cx, row)
        else:
            writable(row)
            last = one(
                cx,
                "SELECT last_seq,last_tx_us FROM chunk WHERE item_id=? ORDER BY chunk_no DESC LIMIT 1",
                item_id,
            ) or {"last_seq": None, "last_tx_us": None}
            require(
                (data.chunk_count, data.record_count, data.last_seq, data.last_tx_us)
                == (
                    row["chunk_count"],
                    row["record_count"],
                    last["last_seq"],
                    last["last_tx_us"],
                ),
                409,
                "CHUNK_GAP",
                "末批计数或时间不符",
                **ack(row),
            )
            cx.execute("INSERT INTO item_end VALUES(?,?,?)", (item_id, summary, now()))
            if data.end_reason == "receiver_failed" and not row["intent"]:
                # A receiver can lose its USB port between commands, even
                # before the transmitter is released. Stop the other nodes now.
                progress(
                    cx,
                    row["run_id"],
                    {"recording", "draining"},
                    "draining",
                    intent="interrupted",
                    failure="接收节点读取失败，请检查供电和接线后重新核验",
                )
            tracing.lane(cx, item_id)
            return ack(lane(cx, item_id, context))
    raise Problem(409, "CHUNK_CONFLICT", "末批摘要冲突")


def chunks(cx, item_id):
    return rows(
        cx,
        """SELECT c.*,a.sha256,a.size_bytes,a.relative_path FROM chunk c
        JOIN asset a USING(asset_id) WHERE item_id=? ORDER BY chunk_no""",
        item_id,
    )


def read_lane(store, blocks):
    frames = []
    for no, b in enumerate(blocks):
        part = unpack(objects.load(store, b))
        if (
            b["chunk_no"] != no
            or b["source_index"] != len(frames)
            or part[0].source_index != len(frames)
            or b["record_count"] != len(part)
        ):
            raise ValueError("块序号、下标或实收数不一致")
        frames.extend(part)
    return frames


def seal(store, key):
    """Call after Tx stop and drain deadline. Finalizing freezes all inputs before I/O."""
    with store.transaction(True) as cx:
        run = find(cx, "run", key)
        sealed = one(
            cx,
            "SELECT * FROM package WHERE run_id=? AND manifest_asset_id IS NOT NULL",
            key,
        )
        if sealed:
            return sealed
        if run["state"] != "finalizing":
            run = progress(cx, key, {"draining"}, "finalizing")
        session = find(cx, "session", run["session_id"])
        radio = json.loads(session["config"])
        pkg = one(cx, "SELECT * FROM package WHERE run_id=?", key)
        pid = pkg["package_id"]
        items = rows(
            cx,
            """SELECT i.*,e.summary FROM item i LEFT JOIN item_end e USING(item_id)
        WHERE package_id=? ORDER BY role""",
            pid,
        )
        blocks = {i["role"]: chunks(cx, i["item_id"]) for i in items}
        mappings = rows(
            cx,
            "SELECT * FROM session_device WHERE session_id=? ORDER BY role",
            run["session_id"],
        )
    errors = {}
    lanes = {}
    expected = {p["role"]: p["path"] for p in radio["rx"]}
    require(set(blocks) == set(expected), 409, "BAD_ROLES", "预期角色不完整")
    for item in items:
        role = item["role"]
        try:
            lanes[role] = read_lane(store, blocks[role])
            if (
                len(lanes[role]) != item["record_count"]
                or len(blocks[role]) != item["chunk_count"]
            ):
                raise ValueError("计数不符")
        except (ValueError, OSError):
            errors[role] = "CORRUPT"
            lanes[role] = []
            continue
        end = json.loads(item["summary"] or "null")
        if not end:
            errors[role] = "MISSING_END"
        elif end["end_reason"] != "complete":
            errors[role] = end["end_reason"]
        elif not lanes[role]:
            errors[role] = "EMPTY"
        elif expected[role] == "cache" and end["cache_count"] != item["record_count"]:
            errors[role] = "CACHE_GAP"
    args = {k: radio[k] for k in ("channel", "secondary", "fmt", "length")}
    try:
        index = index_events(lanes, target=run["target_count"], **args)
    except ValueError:
        errors["$index"] = "AMBIGUOUS"
        index = index_events({r: [] for r in lanes}, target=run["target_count"], **args)
        for r, lane_frames in lanes.items():
            index["excluded"][r] = [
                {"source_index": f.source_index, "reason": "ambiguous"}
                for f in lane_frames
            ]
    if index["selected"] < run["target_count"]:
        errors["$target"] = "SHORT"
    obj = objects.install(store, encode(index).encode(), "application/json")
    manifest = {
        "version": 1,
        "package_id": pid,
        "run": run,
        "session": session,
        "devices": mappings,
        "index_sha256": obj.sha256,
        "errors": errors,
        "items": items,
        "chunks": {
            k: [
                {
                    a: b[a]
                    for a in (
                        "sha256",
                        "source_index",
                        "chunk_no",
                        "record_count",
                        "size_bytes",
                    )
                }
                for b in v
            ]
            for k, v in blocks.items()
        },
    }
    record = objects.install(store, encode(manifest).encode(), "application/json")
    profiles = {}
    for item in items:
        role = item["role"]
        selected = [
            lanes[role][evt["source_index"][role]]
            for evt in index["events"]
            if evt["window_no"]
        ]
        end = json.loads(item["summary"] or "null")
        profile = processing.metrics(
            selected, radio, end=end, target=run["target_count"]
        )
        profile.update(
            excluded=len(index["excluded"][role]),
            end=end,
        )
        profiles[role] = encode(profile)
    terminal = run["intent"] or ("failed" if errors else "completed")
    status = "pending_review" if terminal == "completed" else "incomplete"
    with store.transaction(True) as cx:
        # Another finalizer may have finished while we were checking the raw blocks.
        current = find(cx, "package", pid)
        if current["manifest_asset_id"]:
            return current
        progress(
            cx,
            key,
            {"finalizing"},
            terminal,
            failure=run["failure"] or (encode(errors) if errors else None),
        )
        mid = objects.register(cx, record, "package", pid, "manifest")
        idx = objects.register(cx, obj, "package", pid, "index")
        cx.execute(
            "UPDATE package SET status=?,ended_at=?,matched=?,manifest_asset_id=?,index_asset_id=?,version=version+1 WHERE package_id=?",
            (status, now(), index["matched"], mid, idx, pid),
        )
        for item in items:
            role = item["role"]
            valid = len(lanes[role]) - len(index["excluded"][role])
            cx.execute(
                "INSERT INTO quality VALUES(?,?,?,?,?,?)",
                (
                    uid(),
                    item["item_id"],
                    record.sha256,
                    processing.VERSION,
                    now(),
                    profiles[role],
                ),
            )
            cx.execute(
                "UPDATE item SET valid_count=?,unmatched_count=?,missing_reason=? WHERE item_id=?",
                (valid, valid - index["matched"], errors.get(role), item["item_id"]),
            )
        cx.execute("DELETE FROM receipt WHERE package_id=?", (pid,))
        emit(cx, "package." + status, pid, 2)
        result = find(cx, "package", pid)
    tracing.committed(store, key)
    return result


def recover(store):
    with store.transaction(True) as cx:
        cx.execute(
            "UPDATE session SET state='faulted',ended_at=?,version=version+1 WHERE state IN ('ready','configuring','stopping')",
            (now(),),
        )
        cx.execute("UPDATE node_command SET state='void' WHERE state='queued'")
        cx.execute(
            """UPDATE device_check SET state='recovering',finished_at=?,invalid_reason='Hub 重启，请重新核对板卡空闲状态',version=version+1
            WHERE state IN ('preparing','sending','draining','stopping')""",
            (now(),),
        )
        run = active_run(cx)
        if not run:
            return
        key = run["run_id"]
        if run["state"] in {"settling", "arming"}:
            progress(
                cx, key, {"settling", "arming"}, "interrupted", failure="HUB_RESTART"
            )
            return
        if run["state"] != "finalizing":
            progress(
                cx,
                key,
                {"recording", "draining"},
                "draining",
                intent=run["intent"] or "interrupted",
                failure=run["failure"] or "HUB_RESTART",
            )
    seal(store, key)
