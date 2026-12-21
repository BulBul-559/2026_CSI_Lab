"""Short-lived, read-only views for published H5 and a separate loopback viewer."""

import argparse
import secrets
import shutil
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import APIRouter, FastAPI, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .datasets import info
from .http import Body, Label, Problem, read, require
from .publisher import ready_file
from .reader import Slice, describe, read_slice
from .store import now, uid

hub = APIRouter()
router = APIRouter()
offline = APIRouter()
TTL = 30 * 60 * 1000
MAX_UPLOAD = 4 * 1024**3


def user(request):
    if hasattr(request.app.state, "store"):
        with read(request) as (_, who):
            return who["client_id"]
    return request.cookies.get("viewer")


class Library:
    def __init__(self, root=None):
        self.root = root
        self.views = {}
        self.lock = threading.Lock()

    def put(self, path, owner):
        meta = describe(path, self.root is not None)
        with self.lock:
            require(
                len(self.views) < 32,
                429,
                "VIEW_LIMIT",
                "打开文件过多，请先关闭其他文件",
            )
            meta.update(view_id=uid(), expires_at=now() + TTL)
            self.views[meta["view_id"]] = (owner, path, meta)
        return meta

    def find(self, who, key):
        with self.lock:
            view = self.views.get(key)
            require(
                view and view[0] == who and view[2]["expires_at"] > now(),
                404,
                "EXPIRED",
                "查看会话已关闭或过期",
            )
            view[2]["expires_at"] = now() + TTL
            return view[1], view[2]

    def close(self, who, key):
        with self.lock:
            v = self.views.get(key)
            if v and v[0] == who:
                if self.root:
                    try:
                        v[1].unlink(missing_ok=True)
                    except PermissionError:
                        v[2]["expires_at"] = 0
                        return
                del self.views[key]

    def invalidate(self, path):
        """Hide removed publications from all their short-lived viewers."""
        with self.lock:
            for key in [k for k, (_, p, _) in self.views.items() if p == path]:
                del self.views[key]

    def expire(self):
        with self.lock:
            expired = [
                (o, k)
                for k, (o, _, m) in self.views.items()
                if m["expires_at"] <= now()
            ]
        for owner, key in expired:
            self.close(owner, key)

    def sweep(self, stop):
        while not stop.wait(60):
            self.expire()


class Published(Body):
    release_id: Label


@hub.post("/views")
def view(request: Request, data: Published):
    with read(request) as (cx, who):
        r = info(cx, data.release_id)
    path = ready_file(request.app.state.store, r)
    lib = request.app.state.library
    lib.expire()
    return lib.put(path, who["client_id"])


@offline.post("/views")
def upload(request: Request, file: UploadFile):
    lib = request.app.state.library
    owner = user(request) or secrets.token_urlsafe(32)
    path = lib.root / (uid() + ".h5")
    require(
        file.size
        and file.size <= MAX_UPLOAD
        and file.size + 16777216 < shutil.disk_usage(lib.root).free,
        413,
        "SIZE",
        "文件过大或临时空间不足",
    )
    try:
        with path.open("xb") as target:
            shutil.copyfileobj(file.file, target, 1024**2)
        meta = lib.put(path, owner)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    reply = JSONResponse(meta)
    reply.set_cookie("viewer", owner, httponly=True, samesite="strict")
    return reply


def lookup(request, key):
    return request.app.state.library.find(user(request), key)


@router.get("/views/{key}")
def get(request: Request, key: str):
    return lookup(request, key)[1]


@router.get("/views/{key}/groups/{gid}")
def group(request: Request, key: str, gid: str):
    m = get(request, key)
    require(gid in m["groups"], 404, "BAD_GROUP", "配置不存在")
    return m["groups"][gid]


@router.get("/views/{key}/locations")
def locations(
    request: Request,
    key: str,
    group_id: str,
    cursor: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    g = group(request, key, group_id)
    return {
        "items": g["rx"][cursor : cursor + limit],
        "total": len(g["rx"]),
        "tx": g["tx"],
        "rounds": g["rounds"][cursor : cursor + limit],
    }


@router.post("/views/{key}/slice")
@router.post("/views/{key}/preview")
def signals(request: Request, key: str, data: Slice):
    return read_slice(*lookup(request, key), data)


@router.delete("/views/{key}")
def close(request: Request, key: str):
    request.app.state.library.close(user(request), key)
    return {"closed": True}


def standalone():
    @asynccontextmanager
    async def lifespan(app):
        with tempfile.TemporaryDirectory(prefix="csi-view-") as folder:
            lib = Library(Path(folder))
            app.state.library = lib
            stop = threading.Event()
            worker = threading.Thread(target=lib.sweep, args=(stop,))
            worker.start()
            try:
                yield
            finally:
                stop.set()
                worker.join()

    app = FastAPI(lifespan=lifespan, openapi_url=None)

    @app.exception_handler(Problem)
    async def failed(req, exc):
        return JSONResponse({"error": exc.error}, exc.status)

    @app.middleware("http")
    async def boundary(req, call_next):
        if (
            req.url.hostname not in ("127.0.0.1", "localhost")
            or req.client.host not in ("127.0.0.1", "::1")
            or (
                req.method != "GET"
                and req.headers.get("origin") != str(req.base_url).rstrip("/")
            )
        ):
            return await failed(req, Problem(403, "WRONG_SCOPE", "只允许本机同源访问"))
        if req.method == "POST":
            size = req.headers.get("content-length", "")
            if (
                not size.isdigit()
                or len(size) > 11
                or int(size) > MAX_UPLOAD + 65536
                or req.headers.get("transfer-encoding")
            ):
                return await failed(req, Problem(413, "SIZE", "文件大小上限为 4 GiB"))
        resp = await call_next(req)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    app.include_router(offline, prefix="/api/v1")
    app.include_router(router, prefix="/api/v1")
    static = Path(__file__).resolve().parents[1] / "web" / "dist"
    if (static / "index.html").is_file():

        @app.get("/viewer")
        def index():
            return FileResponse(static / "index.html")

        @app.get("/")
        def home():
            from fastapi.responses import RedirectResponse

            return RedirectResponse("/viewer")

        app.mount("/assets", StaticFiles(directory=static / "assets"))
    return app


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--port", type=int, default=8792)
    uvicorn.run(
        standalone(), host="127.0.0.1", port=cli.parse_args().port, proxy_headers=False
    )
