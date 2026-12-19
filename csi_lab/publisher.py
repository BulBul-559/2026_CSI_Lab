"""Single export worker on PC-A. Never serve incomplete files."""

import hashlib
import json
import logging
import os
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import hdf
from .datasets import info
from .http import Problem, find, read, require
from .store import emit, now, one

router = APIRouter()


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ready_file(store, record):
    require(record["state"] == "ready", 409, "NOT_READY", "发布文件尚不可用")
    path = store.root / "exports" / (record["release_id"] + ".h5")
    require(
        path.is_file()
        and path.stat().st_size == record["size_bytes"]
        and checksum(path) == record["sha256"],
        409,
        "CORRUPT",
        "发布文件缺失或校验失败",
    )
    return path


@router.get("/releases/{key}/file")
def download(request: Request, key: str):
    store = request.app.state.store
    with read(request) as (cx, _):
        record = info(cx, key)
    path = ready_file(store, record)
    require(
        "," not in request.headers.get("range", ""), 416, "BAD_RANGE", "只支持单段下载"
    )
    return FileResponse(
        path,
        filename=path.name,
        media_type="application/x-hdf5",
        headers={"ETag": '"' + record["sha256"] + '"'},
    )


class StopExport(Exception):
    pass


class Publisher:
    def __init__(self, store):
        self.store = store
        self.stop_event = threading.Event()
        self.worker = threading.Thread(target=self.loop, name="csi-export")

    def start(self):
        with self.store.transaction(True) as cx:
            cx.execute(
                "UPDATE work SET state='failed',error='Hub 重启，发布未完成',updated_at=?,version=version+1 WHERE kind='publish' AND state='running'",
                (now(),),
            )
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.worker.join()

    def loop(self):
        while not self.stop_event.wait(0.35):
            try:
                with self.store.transaction() as cx:
                    pending = one(
                        cx,
                        "SELECT work_id FROM work WHERE kind='publish' AND state='queued' ORDER BY work_id LIMIT 1",
                    )
                if pending:
                    self.execute(pending["work_id"])
            except Exception:
                logging.getLogger(__name__).exception("Publisher unavailable")
                self.stop_event.wait(1)

    def execute(self, wid):
        with self.store.transaction(True) as cx:
            record = one(cx, "SELECT * FROM release WHERE work_id=?", wid)
            cx.execute(
                "UPDATE work SET state='running',updated_at=?,version=version+1 WHERE work_id=?",
                (now(), wid),
            )
            emit(cx, "work.running", wid, find(cx, "work", wid)["version"])
        rid = record["release_id"]
        tmp = self.store.root / "staging" / (rid + ".part")
        final = self.store.root / "exports" / (rid + ".h5")
        last = None

        def progress(i):
            nonlocal last
            if self.stop_event.is_set():
                raise StopExport()
            if last and time.monotonic() - last < 0.35:
                return
            last = time.monotonic()
            with self.store.transaction(True) as cx:
                if find(cx, "work", wid)["cancel"]:
                    raise StopExport()
                cx.execute(
                    "UPDATE work SET completed=?,updated_at=? WHERE work_id=?",
                    (i, now(), wid),
                )

        try:
            meta = {
                k: record[k]
                for k in (
                    "release_id",
                    "created_at",
                    "revision_no",
                    "operator_id",
                    "completeness",
                    "note",
                    "validation_hash",
                )
            }
            hdf.export(self.store, tmp, json.loads(record["snapshot"]), meta, progress)
            with tmp.open("r+b") as f:
                os.fsync(f.fileno())
            sha = checksum(tmp)
            size = tmp.stat().st_size
            with self.store.transaction(True) as cx:
                if find(cx, "work", wid)["cancel"] or self.stop_event.is_set():
                    raise StopExport()
                if final.exists():
                    raise FileExistsError(final.name)
                os.rename(tmp, final)
                cx.execute(
                    "UPDATE release SET size_bytes=?,sha256=? WHERE release_id=?",
                    (size, sha, rid),
                )
                cx.execute(
                    "UPDATE work SET state='ready',version=version+1,completed=total,updated_at=? WHERE work_id=?",
                    (now(), wid),
                )
                emit(cx, "release.ready", rid, record["revision_no"], work_id=wid)
        except Exception as exc:
            state = "cancelled" if isinstance(exc, StopExport) else "failed"
            if state == "failed":
                logging.getLogger(__name__).exception("Export %s", rid)
            with self.store.transaction(True) as cx:
                msg = (
                    exc.error["message"]
                    if isinstance(exc, Problem)
                    else str(exc)[:240] or "已中止"
                )
                cx.execute(
                    "UPDATE work SET state=?,error=coalesce(error,?),version=version+1,updated_at=? WHERE work_id=?",
                    (state, msg, now(), wid),
                )
                emit(cx, "work." + state, wid, find(cx, "work", wid)["version"])
        finally:
            tmp.unlink(missing_ok=True)
