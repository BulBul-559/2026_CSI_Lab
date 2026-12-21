"""P0. Correlate by ID. Only subtract readings within a single Hub process."""

import json
import logging
import sqlite3
import time

from .http import require
from .store import one, rows, uid

PHASES = {"recording", "draining", "finalizing"}


def start(cx, key):
    cx.execute("INSERT INTO run_trace(run_id,trace_id) VALUES(?,?)", (key, uid()))


def mark(cx, key, state):
    if state in PHASES:
        # Cancellation or coordinator recovery must not reset the drain timer.
        cx.execute(
            f"UPDATE run_trace SET {state}_ns=? WHERE run_id=? AND {state}_ns IS NULL",
            (time.monotonic_ns(), key),
        )


def lane(cx, item_id, *, first=False):
    col = "first_ns" if first else "end_ns"
    cx.execute(
        f"""INSERT INTO item_trace(item_id,{col}) VALUES(?,?)
        ON CONFLICT(item_id) DO UPDATE SET {col}=excluded.{col} WHERE {col} IS NULL""",
        (item_id, time.monotonic_ns()),
    )


def committed(store, key):
    stamp = time.monotonic_ns()
    # A lost sample must never turn a committed Package into a failed run.
    try:
        with store.transaction(True) as cx:
            cx.execute(
                """UPDATE run_trace SET committed_ns=? WHERE run_id=? AND committed_ns IS NULL
                AND EXISTS(SELECT 1 FROM run JOIN session USING(session_id)
                WHERE run_id=? AND hub_epoch=?)""",
                (stamp, key, key, store.epoch),
            )
    except sqlite3.Error:
        logging.getLogger(__name__).exception(
            "Trace commit unavailable for run %s", key
        )


def report(cx, key):
    result = one(
        cx,
        """SELECT t.*,r.state,r.station_id,r.plan_version_id,r.failure,r.frame_epoch,
        r.session_id,r.target_count,s.generation,s.hub_epoch,s.config,p.package_id,p.matched
        FROM run_trace t JOIN run r USING(run_id) JOIN session s USING(session_id)
        LEFT JOIN package p USING(run_id) WHERE t.run_id=?""",
        key,
    )
    require(result, 404, "TRACE_UNAVAILABLE", "此轮录制没有计时记录")
    result["queue"] = one(
        cx,
        """SELECT queue_id,visit_id,line_id,attempt_id FROM queue_attempt
        JOIN queue_line USING(line_id) WHERE run_id=?""",
        key,
    )
    result["config"] = json.loads(result["config"])
    result["devices"] = {
        d["role"]: json.loads(d["mapping"])
        for d in rows(
            cx,
            "SELECT role,mapping FROM session_device WHERE session_id=?",
            result["session_id"],
        )
    }
    result["lanes"] = rows(
        cx,
        """SELECT role,record_count,valid_count,missing_reason,chunk_count,first_ns,end_ns
        FROM item LEFT JOIN item_trace USING(item_id) WHERE package_id=? ORDER BY role""",
        result["package_id"],
    )
    result["agents"] = []
    for cmd in rows(
        cx,
        """SELECT node_id,type,result FROM node_command
        WHERE run_id=? AND type IN ('drain','abort') ORDER BY command_no""",
        key,
    ):
        ack = json.loads(cmd.pop("result") or "{}")
        transfer = ack.get("evidence", {}).get("transfer")
        if (
            not isinstance(transfer, dict)
            or transfer.get("trace_id") != result["trace_id"]
        ):
            transfer = None
        result["agents"].append(dict(**cmd, transfer=transfer, error=ack.get("error")))
    begin, end = result["draining_ns"], result["committed_ns"]
    result["drain_ms"] = (
        (end - begin) / 1e6
        if result["state"] == "completed"
        and begin is not None
        and end is not None
        and end >= begin
        else None
    )
    return result
