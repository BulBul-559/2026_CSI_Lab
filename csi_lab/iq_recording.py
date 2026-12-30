"""Exclusive, confirmed IQ snapshots. No CSI packet or queue semantics."""

import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event, local
from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from . import iq_archive as archive
from . import iq_decode, iq_plans, iq_queue, iq_scheduled, plans
from . import iq_visits as visits
from .http import (
    Body,
    Change,
    Label,
    command,
    find,
    match,
    read,
    require,
    session_key,
    session_token,
)
from .http import local as local_request
from .iq_capture_blocks import BlockJournal
from .store import encode, now, one, rows, uid

router = APIRouter(prefix="/iq")
router.include_router(visits.router)
router.include_router(iq_queue.router)
router.include_router(iq_decode.router)
log = logging.getLogger(__name__)
ACTIVE = ("queued", "recording", "stopping")
SEGMENTED = ("iqb1", "iqw1")


class Prepare(Body):
    plan_hash: Label
    management_confirmed: bool = False
    transmission_confirmed: bool = Field(default=False, strict=True)


class Start(Prepare):
    confirmation_id: Label
    position_confirmed: bool


class Review(Body):
    decision: Literal["accepted", "rejected"]
    note: str = Field(default="", max_length=2000)


def recover(cx):
    """Never resume acquisition or automatically change a board on Hub restart."""
    iq_decode.recover(cx)
    cx.execute("DELETE FROM iq_confirmation")
    for row in rows(cx, "SELECT run_id FROM iq_run WHERE state IN (?,?,?)", *ACTIVE):
        archive.update(cx, row["run_id"], "interrupted", error="HUB_RESTARTED")


class RecordingService:
    def __init__(self, store, adapter=None, *, matlab=None):
        self.store = store
        self.decoder = iq_decode.DecodeService(store, matlab)
        self.adapter = adapter
        self.anchor = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="iq-record")
        self.stopping = Event()
        self.current = None
        self._reader = local()

    def cancel(self, key):
        current = self.current
        if current and current[0]["run_id"] == key:
            current[2].set()

    def stop_capture(self):
        self.stopping.set()
        self.decoder.stopping.set()
        current = self.current
        if current:
            current[2].set()
        self.pool.shutdown(wait=True)

    def submit(self, key, token):
        try:
            self.pool.submit(self._run, key, token)
        except RuntimeError:
            with self.store.transaction(True) as cx:
                archive.update(cx, key, "interrupted", error="HUB_STOPPING")

    @contextmanager
    def _lease_query(self):
        reader = getattr(self._reader, "lease", None)
        if reader is None:
            with self.store.transaction() as cx:
                yield cx
            return
        try:
            yield reader
        except sqlite3.Error as exc:
            raise RuntimeError("无法确认当前授权，已停止 IQ 回读") from exc

    def _valid(self, *, allow_restore):
        current = self.current
        if not current or self.stopping.is_set():
            return False
        run, token, stop = current
        if not allow_restore and stop.is_set():
            return False
        snapshot = run["snapshot"]
        pre = snapshot["preflight"]
        if pre.get("readout") == "anchor":
            with self._lease_query() as cx:
                return iq_scheduled.valid(
                    cx, run, token, self.store.epoch, allow_restore=allow_restore
                )
        via = None
        if pre.get("readout") == "iqw1":
            via = snapshot["bridge_device_id"]
            if not via or via != snapshot["plan"]["bridge"] or via == run["device_id"]:
                return False
        with self._lease_query() as cx:
            state = one(
                cx,
                """SELECT r.state FROM iq_run r JOIN client_session s USING(client_id,operator_id)
                JOIN client c USING(client_id) JOIN operator o USING(operator_id)
                JOIN device d USING(device_id)
                WHERE r.run_id=? AND r.hub_epoch=? AND r.deadline>?
                AND d.version=? AND d.physical_id=? AND d.model=?
                AND (? IS NULL OR (s.version=? AND EXISTS (
                    SELECT 1 FROM device b WHERE b.device_id=? AND b.model='C5'
                    AND b.version=? AND b.physical_id=?)))
                AND s.token_hash=? AND s.expires_at>?
                AND c.local AND c.revoked_at IS NULL AND o.active""",
                run["run_id"],
                self.store.epoch,
                now(),
                snapshot["device_version"],
                pre["physical_id"],
                pre["board"],
                via,
                snapshot.get("session_version"),
                via,
                snapshot.get("bridge_device_version"),
                pre.get("bridge_mac"),
                token,
                now(),
            )
            return bool(
                state
                and (
                    state["state"] == "recording"
                    or (allow_restore and state["state"] == "stopping")
                )
            )

    def authorized(self):
        return self._valid(allow_restore=False)

    def owns_lease(self):
        return self._valid(allow_restore=True)

    def _run(self, key, token):
        while key:
            key = self._one(key, token)

    def _one(self, key, token):
        stop = Event()
        state, error = "incomplete", "IQ_CAPTURE_FAILED"
        recovery = {}
        try:
            with self.store.transaction(True) as cx:
                run = archive.detail(cx, key)
                if run["state"] != "queued" or self.stopping.is_set():
                    if run["state"] in ACTIVE:
                        archive.update(cx, key, "interrupted", error="STOPPED")
                    return
                self.current = run, token, stop
                archive.update(cx, key, "recording")
            if not self.authorized():
                state, error = "interrupted", "IQ_LEASE_LOST"
            else:
                if run["snapshot"]["preflight"].get("readout") == "anchor":
                    error, recovery = iq_scheduled.record(self, run)
                elif run["snapshot"]["preflight"].get("readout") in SEGMENTED:
                    # Check the current lease before and after each block on
                    # the worker thread, without reopening SQLite for each one.
                    with self.store.live_reader() as self._reader.lease:
                        try:
                            error, recovery = self._record(run, stop)
                        finally:
                            del self._reader.lease
                else:
                    error, recovery = self._record(run, stop)
                if not error:
                    state = "pending_review"
        except Exception:
            log.exception("IQ snapshot failed for %s", key)
        finally:
            self.current = None
        ticket = None
        with self.store.transaction(True) as cx:
            row = archive.detail(cx, key)
            if row["state"] not in ACTIVE:
                return
            if row["state"] == "stopping" or stop.is_set():
                state, error = "interrupted", error or "STOPPED"
            archive.update(cx, key, state, error=error)
            following = (
                visits.advance(cx, self, run, token, recovery)
                if state == "pending_review"
                and run["snapshot"]["plan"]["source"] == "listen"
                else None
            )
            # A crash after the checkpoint may have interrupted WFREE. Never
            # replace that durable readback history with an empty error record.
            if recovery:
                cx.execute(
                    "UPDATE iq_run SET recovery=? WHERE run_id=?",
                    (encode(recovery), key),
                )
            if (
                state == "pending_review"
                and self.decoder.enabled
                and "anchor" in recovery
            ):
                saved = archive.detail(cx, key)
                if iq_decode.eligible(saved):
                    ticket = self.decoder.prepare(cx, saved, automatic=True)
        if ticket:
            self.decoder.submit(*ticket)
        return following

    def _reserve_wireless(self, run, meta, proof):
        # A restart in WSNAP or a long transfer must not lose the identity
        # of the cache. This is an intent, never proof of a completed trigger.
        evidence = {
            "recovery": "trigger_unconfirmed",
            "receiver_boot": meta["boot_id"],
            "bridge_boot": meta["bridge_boot_id"],
            "iqw1": [proof],
        }
        with self.store.transaction(True) as cx:
            count = cx.execute(
                """UPDATE iq_run SET recovery=?
                WHERE run_id=? AND hub_epoch=? AND state='recording' AND recovery='{}'""",
                (encode(evidence), run["run_id"], self.store.epoch),
            ).rowcount
            if count != 1:
                raise RuntimeError("IQW1 无法登记唯一采样请求，未触发")

    def _reserve_blocks(self, run, meta, proofs):
        # Keep the identities of all released segments and of the *next*
        # request. On process loss, a frozen buffer must never be retriggered
        # merely because its last UART exchange was not acknowledged.
        n = len(proofs)
        if (
            not 1 <= n == meta["round"] <= run["rounds"]
            or proofs[-1]["boot"] != meta["boot_id"]
            or any(
                not (p.get("released") and p.get("identity_confirmed"))
                for p in proofs[:-1]
            )
        ):
            raise RuntimeError("IQB1 上一轮释放或当前身份未确认，未触发")
        intent = encode(
            {
                "recovery": "trigger_unconfirmed",
                "receiver_boot": meta["boot_id"],
                "iqb1": proofs,
            }
        )
        with self.store.transaction(True) as cx:
            previous = one(
                cx,
                """SELECT recovery FROM iq_run WHERE run_id=? AND hub_epoch=? AND state='recording'
                   AND (SELECT COUNT(*) FROM iq_segment s WHERE s.run_id=iq_run.run_id)=?""",
                run["run_id"],
                self.store.epoch,
                n - 1,
            )
            if not previous:
                raise RuntimeError("IQB1 采集状态或轮次不符，未触发")
            prior = json.loads(previous["recovery"])
            if (n == 1 and prior != {}) or (
                n > 1
                and (
                    prior.get("recovery") != "release_unconfirmed"
                    or [p["tag"] for p in prior.get("iqb1", [])]
                    != [p["tag"] for p in proofs[:-1]]
                )
            ):
                raise RuntimeError("IQB1 上一轮持久化凭据不符，未触发")
            cx.execute(
                "UPDATE iq_run SET recovery=? WHERE run_id=?", (intent, run["run_id"])
            )

    def _record(self, run, stop):
        pre = run["snapshot"]["preflight"]
        n = 0
        meta = {}
        boot = None
        readout = pre.get("readout")
        radio = readout == "iqw1"
        journal = (
            BlockJournal(
                run["run_id"],
                run["item_id"],
                reserve=(lambda meta, proof: self._reserve_wireless(run, meta, proof))
                if radio
                else (lambda meta, proofs: self._reserve_blocks(run, meta, proofs)),
            )
            if readout in SEGMENTED
            else None
        )
        options = {"journal": journal} if journal else {}
        receipts = {readout: journal.receipts} if journal else {}
        try:
            with closing(
                self.adapter.batch(pre, stop, run["rounds"], **options)
            ) as stream:
                for raw, meta in stream:
                    n += 1
                    if n > run["rounds"]:
                        return "IQ_ROUND_MISMATCH", {"recovery": "isolated", **receipts}
                    if n == 1:
                        boot = meta.get("boot_id")
                    mismatch = (
                        "IQ_BOOT_CHANGED" if meta.get("boot_id") != boot else None
                    )
                    if journal and not self.authorized():
                        mismatch = "IQ_LEASE_LOST"
                    error = archive.save(
                        self.store,
                        run,
                        n,
                        raw,
                        meta,
                        forced_error=mismatch,
                        **options,
                    )
                    if journal and not error and not self.authorized():
                        # Do not resume the suspended generator into WFREE/QBSAVE.
                        error = "IQ_LEASE_LOST"
                    if error:
                        return error, {"recovery": "isolated", **receipts}
            error = None if n == run["rounds"] else "IQ_ROUND_MISMATCH"
            if journal and (
                error
                or len(journal.receipts) != n
                or not all(
                    r.get("identity_confirmed") is True and r.get("released") is True
                    for r in journal.receipts
                )
            ):
                return error or f"{readout.upper()} 缓存释放或板卡身份未确认", {
                    "recovery": "isolated",
                    **receipts,
                }
            if radio and (
                not self.authorized()
                or meta.get("recovery") != "confirmed"
                or not meta.get("restored_boot_id")
                or meta["restored_boot_id"] in (pre["boot_id"], boot)
            ):
                return "无线接收板回切或设备授权未确认", {
                    "recovery": "isolated",
                    **receipts,
                }
        except sqlite3.Error:
            if not journal:
                raise
            log.exception("IQ archive failed for %s", run["run_id"])
            return f"{readout.upper()} 归档失败，未确认缓存释放", {
                "recovery": "isolated",
                **receipts,
            }
        except (OSError, ValueError, RuntimeError) as exc:
            meta = getattr(exc, "meta", {})
            raw = getattr(exc, "raw", b"")
            error = str(exc)[:500] or "IQ_CAPTURE_FAILED"
            if raw and n < run["rounds"]:
                try:
                    archive.save(self.store, run, n + 1, raw, meta, forced_error=error)
                except (OSError, ValueError, RuntimeError, sqlite3.Error):
                    if not journal:
                        raise
                    # Even a failed prefix write must not erase the readback
                    # journal. An operator may still need to rescue the cache.
                    log.exception("IQ partial archive failed for %s", run["run_id"])
                    return f"{readout.upper()} 未能保存不完整段，已隔离", {
                        "recovery": "isolated",
                        **receipts,
                    }
            if journal and not meta.get("recovery"):
                meta["recovery"] = "isolated"
        recovery = {
            k: meta[k]
            for k in ("recovery", "restored_boot_id", "switch", "trigger_requested")
            if k in meta
        }
        return error, {**recovery, **receipts}


@router.get("/plans/{plan_id}/stations")
def stations(request: Request, plan_id: str, station_id: str | None = None):
    with read(request) as (cx, who):
        inputs, plan_hash = visits.plan_inputs(cx, plan_id)
        reason = visits.reason(request.app.state.iq_recording, inputs)
        extra = {}
        if inputs["plan"]["bridge"]:
            bridge = find(cx, "device", inputs["plan"]["bridge"])
            extra = {
                "bridge_device_id": bridge["device_id"],
                "bridge_device_name": bridge["alias"] or bridge["label"],
                "readout": "iqw1" if iq_plans.wireless_snapshot(inputs) else None,
            }
        devices = {
            r["role"]: find(cx, "device", r["device"]) for r in inputs["plan"]["rx"]
        }
        stations = plans.station_rows(cx, plan_id, station_id=station_id)
        if station_id is not None:
            find(cx, "station", station_id)
            require(stations, 409, "PLAN_CHANGED", "该站不属于当前活动计划")
        if inputs["plan"]["source"] == "scheduled":
            reason, extra = iq_scheduled.availability(
                cx,
                request.app.state.iq_recording,
                inputs,
                plan_hash,
                stations,
                admin=who["local"] and local_request(request),
            )
        latest = {
            r["station_id"]: r
            for r in rows(
                cx,
                """SELECT station_id,run_id,state,version,
                error,created_at,updated_at,rounds FROM iq_run r WHERE plan_version_id=? AND
                rowid=(SELECT max(rowid) FROM iq_run WHERE station_id=r.station_id
                AND plan_version_id=r.plan_version_id)""",
                plan_id,
            )
        }
        for v in stations:
            v["latest"] = latest.get(v["station_id"])
            for rx in v["rx"]:
                d = devices[rx["role"]]
                rx.update(
                    device_name=d["alias"] or d["label"], device_id=d["device_id"]
                )
        return {
            "plan_hash": plan_hash,
            "items": stations,
            "available": not reason,
            "reason": reason,
            **extra,
        }


@router.post("/stations/{station_id}/prepare")
def prepare(request: Request, station_id: str, body: Prepare):
    service = request.app.state.iq_recording

    def apply(cx, who):
        snapshot = visits.snapshot(
            cx,
            service,
            station_id,
            body.plan_hash,
            management_confirmed=body.management_confirmed,
            transmission_confirmed=body.transmission_confirmed,
            session_version=who["version"],
        )
        token, expires = visits.remember(
            cx,
            service,
            who,
            station_id,
            snapshot["station"]["plan_version_id"],
            snapshot,
        )
        pre = snapshot["preflight"]
        return Change(
            "iq.prepared",
            station_id,
            {
                "confirmation_id": token,
                "expires_at": expires,
                "plan_hash": body.plan_hash,
                "station_id": station_id,
                "preflight": pre,
                "rounds": snapshot["plan"]["capture"]["rounds"],
                "bytes_per_round": pre["sample_count"]
                * 2
                * (len(snapshot["lanes"]) if "lanes" in snapshot else 1),
                **{
                    k: snapshot[k]
                    for k in ("bridge_device_id", "bridge_device_name")
                    if k in snapshot
                },
            },
        )

    return command(request, body, apply, admin=True)


@router.post("/stations/{station_id}/start")
def start(request: Request, station_id: str, body: Start):
    service = request.app.state.iq_recording
    key = uid()
    created = False

    def apply(cx, who):
        nonlocal created
        confirmation = visits.confirmation_for(cx, service, who, station_id, body)
        snapshot = visits.snapshot(
            cx,
            service,
            station_id,
            body.plan_hash,
            management_confirmed=body.management_confirmed,
            transmission_confirmed=body.transmission_confirmed,
            session_version=who["version"],
        )
        visits.consume(cx, confirmation, snapshot)
        visits.enqueue(cx, service, who, key, body.plan_hash, snapshot)
        created = True
        return Change(
            "iq.queued",
            key,
            {
                "run_id": key,
                "state": "queued",
                "version": 1,
                "url": f"/api/v1/iq/runs/{key}",
            },
            202,
        )

    reply = command(request, body, apply, admin=True)
    if created:
        service.submit(key, session_key(request, session_token(request)))
    return reply


@router.get("/stations/{station_id}/runs")
def history(
    request: Request,
    station_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    before: str | None = None,
):
    with read(request) as (cx, _):
        station = find(cx, "station", station_id)
        require(
            find(cx, "task", station["task_id"])["kind"] == "iq",
            409,
            "WRONG_KIND",
            "请使用 IQ 采集计划",
        )
        if before:
            require(
                one(
                    cx,
                    "SELECT 1 FROM iq_run WHERE station_id=? AND run_id=?",
                    station_id,
                    before,
                ),
                400,
                "IQ_CURSOR",
                "找不到该站次的记录游标",
            )
        page = rows(
            cx,
            """SELECT r.run_id,r.state,r.error,r.version,r.rounds,r.created_at,
                  r.updated_at,v.note review_note FROM iq_run r LEFT JOIN iq_review v USING(run_id)
                  WHERE r.station_id=? AND (? IS NULL OR r.rowid < (
                      SELECT rowid FROM iq_run WHERE run_id=?))
                  ORDER BY r.rowid DESC LIMIT ?""",
            station_id,
            before,
            before,
            limit + 1,
        )
        return {
            "items": page[:limit],
            "has_more": len(page) > limit,
            "next_cursor": page[limit - 1]["run_id"] if len(page) > limit else None,
        }


@router.get("/runs/{run_id}")
def run_detail(request: Request, run_id: str):
    with read(request) as (cx, who):
        result = archive.result(cx, run_id)
    if result["snapshot"].get("preflight", {}).get("readout") == "anchor":
        from .iq_anchor_archive import transmission_failure

        if tx := transmission_failure(result):
            result["transmission"] = tx
        if info := iq_decode.describe(
            result,
            enabled=request.app.state.iq_recording.decoder.enabled,
            local=bool(who["local"] and local_request(request)),
        ):
            result["decode"] = info
    return result


@router.post("/runs/{run_id}/stop")
def stop(request: Request, run_id: str, body: Body):
    def apply(cx, _):
        run = archive.detail(cx, run_id)
        match(request, run)
        require(run["state"] in ACTIVE, 409, "IQ_DONE", "录制已结束")
        archive.update(cx, run_id, "stopping")
        return Change("iq.stop_requested", run_id, archive.detail(cx, run_id))

    response = command(request, body, apply, admin=True)
    request.app.state.iq_recording.cancel(run_id)
    return response


@router.post("/runs/{run_id}/review")
def review(request: Request, run_id: str, body: Review):
    def apply(cx, who):
        run = archive.result(cx, run_id)
        match(request, run)
        require(
            run["state"] == "pending_review",
            409,
            "IQ_NOT_REVIEWABLE",
            "仅完整的待审核组可审核",
        )
        require(
            not iq_decode.running(run),
            409,
            "IQ_DECODING",
            "请等待本轮离线解码结束后再审核",
        )
        if body.decision == "accepted":
            archive.verify(request.app.state.store, cx, run)
        cx.execute(
            "INSERT INTO iq_review VALUES(?,?,?,?,?)",
            (run_id, who["operator_id"], body.decision, body.note.strip(), now()),
        )
        archive.update(cx, run_id, body.decision)
        return Change("iq.reviewed", run_id, archive.detail(cx, run_id))

    return command(request, body, apply)


@contextmanager
def _reader(request):
    gate = request.app.state.iq_slots
    with read(request) as (cx, _):
        require(gate.acquire(blocking=False), 503, "IQ_BUSY", "请稍后重试")
        try:
            yield request.app.state.store, cx
        finally:
            gate.release()


@router.get("/runs/{run_id}/preview")
def preview(
    request: Request,
    run_id: str,
    round_no: int = Query(default=1, ge=1),
    lane: int = Query(default=1, ge=1, le=2),
):
    with _reader(request) as (store, cx):
        return archive.waveform(store, cx, run_id, round_no, lane)


@router.get("/runs/{run_id}/export")
def export(request: Request, run_id: str, research: bool = False):
    with _reader(request) as (store, cx):
        data = archive.export(store, cx, run_id, research=research)
    return Response(
        data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="iq-{run_id}.h5"'},
    )
