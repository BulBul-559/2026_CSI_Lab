"""Single-owner data directory, short read snapshots and serialized writes."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from time import time_ns

from uuid6 import uuid7


def uid():
    return str(uuid7())


def now():
    return time_ns() // 1_000_000


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def one(cx, query, *params):
    row = cx.execute(query, params).fetchone()
    return dict(row) if row is not None else None


def rows(cx, query, *params):
    return [dict(row) for row in cx.execute(query, params)]


def emit(cx, kind, key, version, **data):
    cursor = cx.execute(
        "INSERT INTO event(at,type,entity_id,version,data) VALUES(?,?,?,?,?)",
        (now(), kind, key, version, encode(data)),
    ).lastrowid
    if cursor % 250 == 0:
        cx.execute("DELETE FROM event WHERE event_id<=?", (cursor - 10000,))
    return cursor


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.epoch = uid()
        self.writer = Lock()
        self.owner = None
        self.open_access = False

    def acquire(self):
        if self.owner:
            raise RuntimeError("Hub already started")
        self.root.mkdir(parents=True, exist_ok=True)
        f = (self.root / ".hub.lock").open("a+b")
        try:
            f.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            f.close()
            raise RuntimeError("数据目录已被占用或不能锁定") from exc
        self.owner = f

    def start(self):
        self.acquire()
        try:
            for d in ("objects", "staging", "exports", "backups"):
                (self.root / d).mkdir(exist_ok=True)
            self._migrate()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.owner:
            self.owner.close()
            self.owner = None

    def _connect(self):
        if self.owner is None:
            raise RuntimeError("Store closed")
        cx = sqlite3.connect(self.root / "lab.sqlite", isolation_level=None)
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA foreign_keys=ON")
        cx.execute("PRAGMA synchronous=FULL")
        return cx

    @contextmanager
    def live_reader(self):
        """Independent read-only statements, no transaction spanning device I/O."""
        cx = self._connect()
        try:
            cx.execute("PRAGMA query_only=ON")
            # _connect uses autocommit. Each completed SELECT releases its
            # snapshot so revocations committed between probes take effect.
            yield cx
        finally:
            cx.close()

    @contextmanager
    def transaction(self, write=False):
        if write:
            self.writer.acquire()
        try:
            cx = self._connect()
            try:
                if not write:
                    cx.execute("PRAGMA query_only=ON")
                with cx:
                    cx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield cx
            finally:
                cx.close()
        finally:
            if write:
                self.writer.release()

    def _migrate(self):
        files = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
        cx = self._connect()
        try:
            version = cx.execute("PRAGMA user_version").fetchone()[0]
            if version > len(files):
                raise RuntimeError("数据库版本过新")
            if not version and one(
                cx, "SELECT name FROM sqlite_master WHERE type='table'"
            ):
                raise RuntimeError("拒绝直接改写旧库")
            if cx.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("需要支持 WAL 的本地存储")
            for index, path in enumerate(files, 1):
                assert path.name.startswith(f"{index:03d}_")
                sql = path.read_text(encoding="utf-8")
                checksum = digest(sql)
                if index <= version:
                    if one(
                        cx, "SELECT sha256 FROM schema_migration WHERE version=?", index
                    ) != {"sha256": checksum}:
                        raise RuntimeError("迁移摘要不一致")
                    continue
                # Rebuilding referenced tables requires toggling SQLite FK
                # enforcement outside BEGIN. Validate before committing the swap.
                rebuild = index in (10, 18)
                if rebuild:
                    cx.execute("PRAGMA foreign_keys=OFF")
                with cx:
                    cx.executescript("BEGIN IMMEDIATE;\n" + sql)
                    if rebuild and cx.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError(f"迁移 {index} 引用校验失败，已回滚")
                    cx.execute(
                        "INSERT INTO schema_migration VALUES (?,?,?)",
                        (index, checksum, now()),
                    )
                    cx.execute(f"PRAGMA user_version={index}")
                if rebuild:
                    cx.execute("PRAGMA foreign_keys=ON")
            if not one(cx, "SELECT 1 FROM operator WHERE is_default"):
                cx.execute(
                    "INSERT INTO operator(operator_id,display_name,is_default,created_at,updated_at) VALUES (?, '个人',1,?,?)",
                    (uid(), now(), now()),
                )
        finally:
            cx.close()
