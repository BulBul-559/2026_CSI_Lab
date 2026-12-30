"""Durable execution of one confirmed visit. The coordinator alone hands off radios."""

import json

from . import checks, control, recording
from .http import Problem, find, require
from .route_plan import task_info
from .store import digest, emit, encode, now, one, rows, uid

LEASE_MS = 20000
MAX_CONFIRM_MS = 900000


def get(cx, key):
    q = find(cx, "queue", key)
    for k in ("scope", "plans", "bindings", "arrival"):
        q[k] = json.loads(q[k] or "null")
    return q


def bump(cx, q, **changes):
    updates = {**changes, "updated_at": now(), "version": q["version"] + 1}
    cx.execute(
        "UPDATE queue SET " + ",".join(k + "=?" for k in updates) + " WHERE queue_id=?",
        (*updates.values(), q["queue_id"]),
    )
    emit(cx, "queue.changed", q["queue_id"], updates["version"])


def give_back(cx, q, state, reason=None):
    bump(
        cx,
        q,
        state=state,
        owner=None,
        actor=None,
        client_id=None,
        lease_until=None,
        arrival=None,
        bindings=None,
        confirmed_at=None,
        fault=reason,
        stop_requested=0,
    )


def next_visit(cx, key):
    return one(
        cx,
        """SELECT * FROM queue_visit v WHERE queue_id=? AND EXISTS(
        SELECT 1 FROM queue_line l WHERE l.visit_id=v.visit_id AND l.state!='accepted')
        ORDER BY ordinal LIMIT 1""",
        key,
    )


def remaining(cx, visit):
    return rows(
        cx,
        """SELECT * FROM queue_line WHERE visit_id=? AND state IN ('waiting','rejected','failed')
        ORDER BY ordinal""",
        visit,
    )


def validate_plan(cx, q):
    changed = []
    for key, t in q["plans"].items():
        actual = task_info(cx, key, q["job_id"])
        if t != actual:
            changed.append(
                {
                    "task_id": key,
                    "expected": t["active_plan_version_id"],
                    "current": actual["active_plan_version_id"],
                    "fields": [k for k in t if t[k] != actual[k]],
                }
            )
    require(
        not changed,
        409,
        "PLAN_CHANGED",
        "计划或任务参数已更新，请重新预览队列",
        changes=changed,
    )


def latest(cx, station):
    return one(
        cx,
        """SELECT package_id FROM visible_package JOIN visible_run USING(run_id) WHERE station_id=?
           ORDER BY package_id DESC LIMIT 1""",
        station,
    )


def check_line(cx, store, q, line):
    t = q["plans"][line["task_id"]]
    station = find(cx, "station", line["station_id"])
    last = latest(cx, line["station_id"])
    prev = one(
        cx,
        """SELECT p.package_id FROM queue_attempt a JOIN visible_package p USING(run_id)
        JOIN queue_line l USING(line_id)
        WHERE l.queue_id=? AND l.station_id=? ORDER BY a.attempt_id DESC LIMIT 1""",
        line["queue_id"],
        line["station_id"],
    )
    require(
        not station["skip_reason"]
        and (last and last["package_id"])
        == (prev["package_id"] if prev else line["baseline_package"])
        and (
            prev
            or line["state"] != "waiting"
            or line["original_version"] == station["version"]
        ),
        409,
        "STATION_CHANGED",
        "原站次已有新记录、跳过或已变更，请重新预览",
    )
    req = checks.Check(
        kind="inspect",
        task_id=t["task_id"],
        leg=line["leg"],
        task_version=t["version"],
        target_count=t["capture"]["target_count"],
        wiring_id=q["scope"]["wiring_id"],
    )
    result = checks.assess(cx, store, req)
    profile = result.get("profile", {})
    if any(not d.get("queue_protocol") for d in profile.get("devices", {}).values()):
        result["can_trial"] = False
        result["items"].append(
            {
                "name": "节点版本",
                "state": "fail",
                "reason": "参与节点需更新至支持联合采集的 Agent",
            }
        )
    return req, result, profile


def inspect(cx, store, q):
    validate_plan(cx, q)
    visit = next_visit(cx, q["queue_id"])
    require(visit, 409, "NO_VISITS", "所有到访均已完成")
    require(not recording.pending(cx), 409, "REVIEW_REQUIRED", "请先处理待审核记录")
    checks_list = []
    for line in remaining(cx, visit["visit_id"]):
        _, res, profile = check_line(cx, store, q, line)
        checks_list.append(
            {
                "line_id": line["line_id"],
                "can_start": res["can_trial"],
                "items": res["items"],
                "fingerprint": profile.get("fingerprint"),
                "differences": profile.get("differences", []),
                "paths": {
                    k: {
                        "port": b["port"],
                        "path": b["path"],
                        "node": b.get("node_name"),
                    }
                    for k, b in profile.get("devices", {}).items()
                },
            }
        )
    return {
        "visit_id": visit["visit_id"],
        "lines": checks_list,
        "can_start": bool(checks_list) and all(c["can_start"] for c in checks_list),
        "fingerprint": digest(
            encode(
                [
                    q["queue_id"],
                    q["version"],
                    visit["visit_id"],
                    [c["fingerprint"] for c in checks_list],
                ]
            )
        ),
    }


def operator(q):
    return {"operator_id": q["actor"], "client_id": q["client_id"]}


def connect(cx, store, q, line):
    validate_plan(cx, q)
    data, res, profile = check_line(cx, store, q, line)
    failures = [i["reason"] for i in res["items"] if i["state"] in ("unknown", "fail")]
    require(res["can_trial"], 409, "NOT_READY", "、".join(failures) or "设备仍被占用")
    # Each inspected line is authorised once for this arrival. Unstarted
    # retakes keep their previous verdict until we actually connect to them.
    remaining_paths = q["bindings"].copy()
    data.confirmed_path = remaining_paths.pop(line["line_id"])
    sid = control.reserve(
        cx, operator(q), store.epoch, data, profile, queue_id=q["queue_id"]
    )
    cx.execute(
        """INSERT INTO queue_attempt(attempt_id,line_id,operator_id,session_id,started_at,stage,placement)
        VALUES(?,?,?,?,?,'connecting',?)""",
        (uid(), line["line_id"], q["actor"], sid, now(), encode(q["arrival"])),
    )
    cx.execute(
        "UPDATE queue_line SET state='connecting' WHERE line_id=?", (line["line_id"],)
    )
    control.queue(cx, find(cx, "session", sid), "configure")
    bump(cx, q, state="running", bindings=encode(remaining_paths))


def begin(cx, q, attempt, session):
    line = attempt["line_id"]
    station = attempt["station_id"]
    validate_plan(cx, q)
    prev = latest(cx, station)
    data = recording.Admission(
        plan_version_id=attempt["plan_version_id"],
        session_id=session["session_id"],
        generation=session["generation"],
        arrival=q["arrival"],
        capture=q["plans"][attempt["task_id"]]["capture"],
        previous_package_id=prev and prev["package_id"],
        reason="联合采集 · " + q["queue_id"],
    )
    result = recording.check(cx, station, data, attempt["attempt_id"])
    key = recording.create_run(cx, operator(q), station, data, result)
    cx.execute(
        "UPDATE queue_attempt SET run_id=?,stage='recording' WHERE attempt_id=?",
        (key, attempt["attempt_id"]),
    )
    cx.execute("UPDATE queue_line SET state='recording' WHERE line_id=?", (line,))
    emit(cx, "run.created", key, 1)
    bump(cx, q)


def active(cx):
    return one(
        cx,
        """SELECT a.*,l.queue_id,l.station_id,l.task_id,l.plan_version_id,l.visit_id
        FROM queue_attempt a JOIN queue_line l USING(line_id) WHERE ended_at IS NULL""",
    )


def finish(cx, q, a, why=None):
    r = one(
        cx,
        """SELECT r.state,r.failure,p.status FROM visible_run r LEFT JOIN visible_package p USING(run_id) WHERE r.run_id=?""",
        a["run_id"],
    )
    done = r and r["state"] == "completed"
    state = (
        {
            "pending_review": "review",
            "rejected": "rejected",
            "accepted": "accepted",
        }.get(r["status"], "failed")
        if done
        else "failed"
    )
    fault = why or a["failure"] or (r and r["failure"])
    if not done and not fault:
        fault = "录制已中断，确认设备空闲后复采"
    cx.execute("UPDATE queue_line SET state=? WHERE line_id=?", (state, a["line_id"]))
    cx.execute(
        "UPDATE queue_attempt SET ended_at=?,failure=?,stage=? WHERE attempt_id=?",
        (now(), fault, a["stage"] if fault else "sealed", a["attempt_id"]),
    )
    if fault:
        give_back(cx, q, "faulted", fault)
    elif q["stop_requested"] or q["lease_until"] <= now():
        give_back(cx, q, "paused", "已完成当前组，恢复前请重新确认到位")
    else:
        advance(cx, q)


def advance(cx, q):
    visit = q["active_visit"]
    todo = remaining(cx, visit)
    # A new rejection is no longer in the confirmed set. Never retry it in
    # this arrival, even when later lines were confirmed for batch retakes.
    if any(not q["bindings"].get(line["line_id"]) for line in todo):
        give_back(cx, q, "paused", "有拒收或失败的组，请核对后复采")
    elif (q["scope"]["review"] == "each" or not todo) and one(
        cx, "SELECT 1 FROM queue_line WHERE visit_id=? AND state='review'", visit
    ):
        if q["state"] != "review":
            bump(cx, q, state="review")
    elif todo:
        bump(cx, q, state="running")
    else:
        give_back(cx, q, "paused" if next_visit(cx, q["queue_id"]) else "completed")


def reviewed(cx, key, decision):
    line = one(
        cx,
        """SELECT l.* FROM queue_line l JOIN queue_attempt a USING(line_id)
        JOIN visible_package p USING(run_id) WHERE p.package_id=? AND a.ended_at IS NOT NULL AND
        a.attempt_id=(SELECT max(attempt_id) FROM queue_attempt WHERE line_id=l.line_id)""",
        key,
    )
    if line:
        cx.execute(
            "UPDATE queue_line SET state=? WHERE line_id=?", (decision, line["line_id"])
        )
        return line["queue_id"]


def after_review(cx, key):
    q = get(cx, key)
    if q["owner"] and not active(cx):
        advance(cx, q)
        if get(cx, key)["version"] == q["version"]:
            bump(cx, q)
    elif not q["owner"]:
        give_back(cx, q, "paused" if next_visit(cx, key) else "completed")
    else:
        bump(cx, q)


def drive(cx, store, key):
    q = get(cx, key)
    a = active(cx)
    expired = q["lease_until"] <= now() or now() - q["confirmed_at"] > MAX_CONFIRM_MS
    paused = expired or q["stop_requested"]
    if a:
        s = find(cx, "session", a["session_id"])
        if a["run_id"] and recording.active_run(cx):
            return  # Let an already-triggered group drain before releasing.
        if s["state"] in ("closed", "faulted"):
            finish(cx, q, a, s["fault"])
        elif s["state"] == "ready":
            if a["run_id"] or paused:
                control.stop(cx, s)
            else:
                try:
                    begin(cx, q, a, s)
                except Problem as exc:
                    cx.execute(
                        "UPDATE queue_attempt SET failure=? WHERE attempt_id=?",
                        (exc.error["message"], a["attempt_id"]),
                    )
                    control.stop(cx, s)
        return
    if paused:
        give_back(cx, q, "paused", "执行权已释放，恢复前请重新确认到位")
        return
    if q["state"] == "review":
        return
    # Scanning stops during the entire recording and readout. A session's
    # release ack must be followed by a fresh idle scan from each participant.
    stale = one(
        cx,
        """WITH last AS (SELECT s.session_id,s.ended_at FROM queue_attempt a
      JOIN queue_line l USING(line_id) JOIN session s USING(session_id)
      WHERE l.visit_id=? AND a.started_at>=? ORDER BY a.attempt_id DESC LIMIT 1)
      SELECT last.ended_at FROM last JOIN session_device d USING(session_id) JOIN node n USING(node_id)
      WHERE coalesce(json_extract(n.capabilities,'$.scanned_at'),0)<=last.ended_at""",
        q["active_visit"],
        q["confirmed_at"],
    )
    if stale:
        if now() - stale["ended_at"] > 6500:
            give_back(
                cx, q, "faulted", "上组已封存，未收到释放后的设备状态，请重新检测"
            )
        return
    todo = remaining(cx, q["active_visit"])
    if not todo or not q["bindings"].get(todo[0]["line_id"]):
        advance(cx, q)
        return
    line = todo[0]
    try:
        connect(cx, store, q, line)
    except Problem as exc:
        why = exc.error["message"]
        cx.execute(
            """INSERT INTO queue_attempt(attempt_id,line_id,operator_id,started_at,ended_at,stage,failure,placement)
            VALUES(?,?,?,?,?,'preflight',?,?)""",
            (
                uid(),
                line["line_id"],
                q["actor"],
                now(),
                now(),
                why,
                encode(q["arrival"]),
            ),
        )
        cx.execute(
            "UPDATE queue_line SET state='failed' WHERE line_id=?", (line["line_id"],)
        )
        give_back(cx, q, "faulted", why)


def recover(cx):
    for row in rows(cx, "SELECT queue_id FROM visible_queue WHERE owner IS NOT NULL"):
        q = get(cx, row["queue_id"])
        a = active(cx)
        if a:
            finish(cx, q, a, "Hub 重启，已停止自动交接，请重新核对")
        else:
            give_back(cx, q, "paused", "Hub 重启，请重新确认现场")
