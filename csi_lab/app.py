import asyncio
import json
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import (
    __version__,
    access,
    analysis,
    archive,
    calibration,
    catalog,
    checks,
    control,
    coverage,
    datasets,
    iq,
    iq_capture,
    iq_esr2,
    iq_local,
    iq_modes,
    iq_observe,
    iq_plans,
    iq_recording,
    iq_records,
    iq_replay,
    iq_schedule,
    joint,
    management,
    nodes,
    packages,
    plans,
    plots,
    projects,
    publisher,
    queues,
    radio,
    recording,
    recovery,
    removal,
    revisions,
    scenes,
    views,
    wiring,
)
from .coordinator import Coordinator
from .http import Problem, read, require
from .live import Window
from .store import Store, digest, encode, now, one, rows, uid


def events(request, epoch, after):
    with read(request) as (cx, _):
        bounds = one(cx, "SELECT min(event_id) lo,max(event_id) hi FROM event")
        if (
            epoch != request.app.state.store.epoch
            or after > (bounds["hi"] or 0)
            or after < (bounds["lo"] or 1) - 1
        ):
            return None
        return rows(
            cx,
            "SELECT * FROM event WHERE event_id>? ORDER BY event_id LIMIT 250",
            after,
        )


async def stream(request, epoch, after):
    beat = time.monotonic()
    while True:
        try:
            batch = await asyncio.to_thread(events, request, epoch, after)
        except Problem:
            yield "event: access.expired\ndata: {}\n\n"
            return
        if batch is None:
            yield "event: snapshot.required\ndata: {}\n\n"
            return
        for item in batch:
            after = item["event_id"]
            item["data"] = json.loads(item["data"])
            yield f"id: {after}\nevent: {item['type']}\ndata: {encode(item)}\n\n"
        if not batch:
            if time.monotonic() - beat >= 10:
                yield ": heartbeat\n\n"
                beat = time.monotonic()
            await asyncio.sleep(0.3)


def create_app(
    root,
    bootstrap_code=None,
    hosts=("127.0.0.1", "localhost", "[::1]"),
    *,
    iq_bindings=None,
    iq_profiles=None,
    iq_anchor=False,
    iq_matlab=None,
    iq_files=(),
):
    store = Store(root)
    store.open_access = bootstrap_code is None
    store.live = Window()

    @asynccontextmanager
    async def lifespan(app):
        store.start()
        try:
            radio.seed(store)
            archive.recover(store)
            with store.transaction(True) as cx:
                joint.recover(cx)
                iq_modes.recover(cx)
                iq_recording.recover(cx)
                iq_observe.recover(cx)
            removal.cleanup(store)
            manager = Coordinator(store)
            exports = publisher.Publisher(store)
            exports.start()
            manager.start()
            try:
                yield
            finally:
                try:
                    app.state.iq_recording.stop_capture()
                    app.state.iq_observe.close()
                    app.state.iq_modes.close()
                    manager.stop()
                    exports.stop()
                finally:
                    # A running offline decoder may outlive all radio work.
                    # Keep the store open until it has retired its ticket.
                    app.state.iq_recording.decoder.close()
        finally:
            store.close()

    app = FastAPI(
        title="CSI Lab",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.store = store
    app.state.library = views.Library()
    app.state.iq_slots = BoundedSemaphore(2)
    app.state.iq_files = iq_replay.mounts(iq_files)
    app.state.iq_modes = iq_local.local_service(store, iq_bindings)
    app.state.iq_recording = iq_recording.RecordingService(store, matlab=iq_matlab)
    if iq_anchor:
        if not iq_bindings or iq_anchor is not True:
            raise ValueError("主动 IQ 台架需要本机三板登记和显式启用")
        from .iq_capture_anchor import AnchorAdapter

        app.state.iq_recording.anchor = AnchorAdapter(app.state.iq_modes)
    app.state.iq_observe = iq_observe.ObservationService(store)
    for service in (app.state.iq_recording, app.state.iq_observe):
        service.adapter = iq_capture.local_adapter(
            app.state.iq_modes,
            iq_profiles,
            authorized=service.authorized,
            owns_lease=service.owns_lease,
            recording=service is app.state.iq_recording,
        )
    app.state.secret = secrets.token_bytes(32)
    app.state.bootstrap_hash = digest(bootstrap_code) if bootstrap_code else None
    app.state.bootstrap_until = now() + 300000

    @app.exception_handler(Problem)
    async def failed(req, exc):
        return JSONResponse(
            {"error": exc.error, "request_id": req.state.request_id}, exc.status
        )

    @app.exception_handler(RequestValidationError)
    async def validation(req, exc):
        fields = [".".join(map(str, error["loc"])) for error in exc.errors()]
        return await failed(
            req, Problem(422, "BAD_INPUT", "参数格式错误", fields=fields)
        )

    @app.exception_handler(sqlite3.OperationalError)
    async def storage(req, exc):
        return await failed(
            req, Problem(503, "STORAGE_UNAVAILABLE", "数据库不可用，请核查磁盘状态")
        )

    @app.middleware("http")
    async def boundary(req, call_next):
        req.state.request_id = uid()
        origin = req.headers.get("origin")
        network = getattr(app.state, "network", None)
        if (
            req.url.hostname not in hosts
            and not (network and req.url.hostname in network.hosts)
        ) or (origin and origin != str(req.base_url).rstrip("/")):
            reply = await failed(req, Problem(403, "WRONG_SCOPE", "拒绝非本站请求"))
        else:
            fresh = None
            if (
                store.open_access
                and req.url.path.startswith("/api/v1/")
                and req.url.path != "/api/v1/health"
                and (
                    not req.cookies.get("lab_trial")
                    or req.url.path == "/api/v1/access/me"
                )
            ):
                try:
                    fresh = await asyncio.to_thread(access.prepare_trial, req)
                except sqlite3.OperationalError as exc:
                    return await storage(req, exc)
            reply = await call_next(req)
            if fresh:
                access.set_cookie(req, reply, "lab_trial", fresh, access.TRIAL_SECONDS)
        reply.headers["X-Request-ID"] = req.state.request_id
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["X-Content-Type-Options"] = "nosniff"
        return reply

    @app.get("/api/v1/health")
    def health():
        with store.transaction() as cx:
            return {
                "version": __version__,
                "open_access": store.open_access,
                "schema": cx.execute("PRAGMA user_version").fetchone()[0],
            }

    @app.get("/api/v1/snapshot")
    def snapshot(request: Request):
        with read(request) as (cx, who):
            watermark = one(cx, "SELECT max(event_id) AS id FROM event")["id"] or 0
            run = recording.active_run(cx)
            return {
                "hub_epoch": store.epoch,
                "event_id": watermark,
                "server_time": now(),
                "identity": who,
                "session": one(
                    cx,
                    """SELECT s.session_id,s.task_id,s.state,s.generation,s.version,
                              q.queue_id,d.device_check_id
                       FROM session s
                       LEFT JOIN queue_attempt a ON a.session_id=s.session_id
                       LEFT JOIN queue_line l ON l.line_id=a.line_id
                       LEFT JOIN visible_queue q ON q.queue_id=l.queue_id
                       LEFT JOIN device_check d ON d.session_id=s.session_id
                       WHERE s.state IN ('configuring','ready','stopping')""",
                ),
                "active_run": recording.run_info(cx, run["run_id"]) if run else None,
                "pending_review": recording.pending(cx),
                "nodes": nodes.directory(cx, store.epoch),
                "current_station": run and run["station_id"],
                "works": rows(
                    cx, "SELECT * FROM work WHERE state IN ('running','queued')"
                ),
            }

    @app.get("/api/v1/events")
    def subscribe(request: Request, hub_epoch: str, after: int = 0):
        with read(request):
            cursor = request.headers.get("last-event-id", str(after))
            require(
                cursor.isascii() and cursor.isdigit() and len(cursor) <= 19,
                400,
                "BAD_INPUT",
                "事件游标非法",
            )
        return StreamingResponse(
            stream(request, hub_epoch, int(cursor)), media_type="text/event-stream"
        )

    for module in (
        access,
        analysis,
        projects,
        calibration,
        catalog,
        management,
        recovery,
        scenes,
        iq,
        iq_esr2,
        iq_modes,
        iq_observe,
        iq_plans,
        iq_recording,
        iq_schedule,
        iq_records,
        iq_replay,
        plans,
        queues,
        radio,
        recording,
        revisions,
        packages,
        plots,
        nodes,
        control,
        coverage,
        checks,
        wiring,
        datasets,
        publisher,
        views,
    ):
        app.include_router(module.router, prefix="/api/v1")
    app.include_router(views.hub, prefix="/api/v1")
    static = Path(__file__).resolve().parents[1] / "web" / "dist"
    if (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="web")
    return app
