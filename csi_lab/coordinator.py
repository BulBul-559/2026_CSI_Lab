"""Serialized capture decisions. Never hold the SQLite writer during object readback."""

import json
import logging
import threading
import time

from . import checks, control, joint, joint_lock
from .archive import seal
from .capacity import CACHE_TARGET, cache_duration_ms, cache_slots, drain_timeout_ms
from .http import Problem
from .recording import active_run, progress, release
from .store import emit, encode, now, one, rows


def close(cx, s, why=None):
    control.void(cx, s)
    state = "faulted" if why else "closed"
    cx.execute(
        "UPDATE session SET state=?,version=version+1,ended_at=?,fault=? WHERE session_id=?",
        (state, now(), why, s["session_id"]),
    )
    emit(cx, "session." + state, s["session_id"], s["version"] + 1)


def fault(cx, s, r, why):
    close(cx, s, why)
    if not r:
        return None
    key = r["run_id"]
    if r["state"] in ("settling", "arming"):
        progress(cx, key, {r["state"]}, "interrupted", failure=why)
        return None
    if r["state"] != "finalizing":
        progress(
            cx,
            key,
            {"recording", "draining"},
            "finalizing",
            intent=r["intent"] or "interrupted",
            failure=r["failure"] or why,
        )
    return key


def complete(commands, kind, stage=""):
    batch = [c for c in commands if c["type"] == kind and c["stage"] == stage]
    return bool(batch) and all(c["state"] == "ack" for c in batch)


def cache_ready(commands, count, period_us):
    # Buffered receivers cannot contribute to matched until drain. A wired
    # receiver on a different host must still listen until the burst finishes.
    sent = next(c for c in commands if c["stage"] == "transmit")
    # A receiver without PSRAM may reserve fewer slots. The bridge uses
    # the same minimum when issuing RUN.
    capacities = [
        board["cache_capacity"]
        for cmd in commands
        if cmd.get("type") == "prepare" and cmd.get("result")
        for board in json.loads(cmd["result"])["evidence"]["boards"].values()
        if board.get("cache_capacity") is not None
    ]
    duration = cache_duration_ms(
        count, period_us, min(capacities, default=cache_slots(CACHE_TARGET))
    )
    return now() - sent["answered_at"] >= duration


def step(cx, s, r, elapsed):
    sid = s["session_id"]
    trial = one(cx, "SELECT * FROM device_check WHERE session_id=?", sid)
    if trial:
        return checks.step(cx, s, trial, close)
    key = r and r["run_id"]
    state = r and r["state"]
    if control.unavailable(cx, sid):
        return fault(cx, s, r, "NODE_LOST")
    if state == "finalizing":
        return key
    if (
        state == "draining"
        and r["intent"]
        and not one(
            cx, "SELECT 1 FROM node_command WHERE type='abort' AND run_id=?", key
        )
    ):
        control.void(cx, s)
        control.queue(cx, s, "abort", r, ttl=6000)
    commands = rows(
        cx,
        "SELECT * FROM node_command WHERE session_id=? AND run_id IS ? AND state!='void'",
        sid,
        key,
    )
    for cmd in commands:
        if cmd["state"] == "queued" and now() > cmd["deadline"]:
            return fault(cx, s, r, "EXPIRED_" + cmd["type"])
        if cmd["result"]:
            result = json.loads(cmd["result"])
            if not result["ok"]:
                if (
                    cmd["type"] == "drain"
                    and state == "draining"
                    and not r["intent"]
                    and any(
                        c["type"] == "drain" and c["state"] == "queued"
                        for c in commands
                    )
                ):
                    # Another worker may still be collecting its last block.
                    # Interrupt it via the normal bounded abort on the next tick.
                    progress(
                        cx,
                        key,
                        {"draining"},
                        "draining",
                        intent="interrupted",
                        failure=result.get("error") or "DRAIN_FAILED",
                    )
                    return None
                if cmd["type"] in ("drain", "abort") and any(
                    c["type"] == "abort" and c["state"] == "queued" for c in commands
                ):
                    # Keep checking deadlines, and let healthy peers stop and
                    # send their buffered records before sealing the package.
                    continue
                return fault(cx, s, r, result.get("error") or "COMMAND_FAILED")
    if s["state"] == "stopping":
        if complete(commands, "stop"):
            close(cx, s)
        return None
    if not r and s["lease_until"] < now():
        control.stop(cx, s)
        return None
    if s["state"] == "configuring":
        if complete(commands, "configure"):
            evidence = {c["node_id"]: json.loads(c["result"]) for c in commands}
            cx.execute(
                "UPDATE session SET state='ready',evidence=?,version=version+1 WHERE session_id=?",
                (encode(evidence), sid),
            )
            emit(cx, "session.ready", sid, s["version"] + 1)
        return None
    if not r:
        return None
    if state == "settling" and elapsed >= r["settle_ms"]:
        r = progress(cx, key, {"settling"}, "arming", frame_epoch=control.epoch(cx))
        control.queue(cx, s, "prepare", r)
    elif state == "arming" and complete(commands, "prepare"):
        try:
            release(cx, key, s["generation"])
        except Problem as exc:
            return fault(cx, s, r, exc.error["code"])
        control.queue(cx, s, "trigger", r, "listen")
    elif state == "recording" and complete(commands, "trigger", "listen"):
        if not any(c["stage"] == "transmit" for c in commands):
            control.queue(cx, s, "trigger", r, "transmit", ttl=6000)
        elif complete(commands, "trigger", "transmit"):
            radio = json.loads(s["config"])
            cache = sum(d["path"] == "cache" for d in radio["rx"])
            if cache and not cache_ready(
                commands, r["target_count"], radio["period_us"]
            ):
                return None
            pkg = one(cx, "SELECT package_id,matched FROM package WHERE run_id=?", key)
            timeout = 15000 + 3 * r["target_count"] * radio["period_us"] / 1000
            if cache or pkg["matched"] >= r["target_count"] or elapsed > timeout:
                r = progress(cx, key, {"recording"}, "draining")
                control.queue(
                    cx, s, "drain", r, ttl=drain_timeout_ms(r["target_count"], cache)
                )
    elif state == "draining" and complete(
        commands, "abort" if r["intent"] else "drain"
    ):
        progress(cx, key, {"draining"}, "finalizing")
        return key
    return None


class Coordinator:
    def __init__(self, store):
        self.store = store
        self.shutdown = threading.Event()
        self.worker = threading.Thread(target=self.loop, name="csi-control")
        self.marker = None

    def tick(self):
        with self.store.transaction() as cx:
            owner = joint_lock.holder(cx)
        if owner:
            with self.store.transaction(True) as cx:
                if joint_lock.holder(cx) == owner:
                    joint.drive(cx, self.store, owner["queue_id"])
        with self.store.transaction() as cx:
            s = control.current(cx)
            unfinished = one(cx, "SELECT run_id FROM run WHERE state='finalizing'")
            if not unfinished and (not s or not s["lease_until"]):
                return
        if unfinished:
            seal(self.store, unfinished["run_id"])
            return
        with self.store.transaction(True) as cx:
            s = control.current(cx)
            if not s or not s["lease_until"]:
                return
            r = active_run(cx)
            marker = (s["session_id"], r and r["run_id"], r and r["state"])
            if self.marker != marker:
                self.marker = marker
                self.started = time.monotonic()
            key = step(cx, s, r, (time.monotonic() - self.started) * 1000)
        if key:
            seal(self.store, key)

    def loop(self):
        while not self.shutdown.wait(0.15):
            try:
                self.tick()
            except Exception:
                logging.getLogger(__name__).exception("Capture coordinator failed")
                self.shutdown.wait(1)

    def start(self):
        self.worker.start()

    def stop(self):
        self.shutdown.set()
        self.worker.join()
