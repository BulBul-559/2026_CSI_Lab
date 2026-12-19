"""Offline PC-A backup, integrity verification and recovery to a new directory."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from .store import Store, emit, encode, now, uid


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def safe(root, name):
    p = root / name
    check(p.resolve() == p and p.is_file(), "文件缺失或指向外部 · " + name)
    return p


def inventory(db):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as cx:
        cx.execute("PRAGMA trusted_schema=OFF")
        check(
            cx.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "数据库完整性检查失败",
        )
        check(
            cx.execute("PRAGMA foreign_key_check").fetchone() is None,
            "数据库外键检查失败",
        )
        for query in (
            "SELECT 1 FROM session WHERE state IN ('configuring','ready','stopping')",
            "SELECT 1 FROM run WHERE state IN ('settling','arming','recording','draining','finalizing')",
            "SELECT 1 FROM work WHERE state IN ('running','queued')",
        ):
            check(
                not cx.execute(query).fetchone(),
                "有未完成的采集或发布，请在 Hub 恢复并结束后备份",
            )
        files = {}
        for name, h, n in cx.execute(
            "SELECT relative_path,sha256,size_bytes FROM asset"
        ):
            check(
                re.fullmatch("[a-f0-9]{64}", h) and name == f"objects/{h[:2]}/{h}",
                "异常对象路径",
            )
            files[name] = [h, n]
        for rid, h, n in cx.execute(
            "SELECT release_id,sha256,size_bytes FROM release JOIN work USING(work_id) WHERE state='ready'"
        ):
            check(re.fullmatch("[a-f0-9-]{36}", rid), "异常发布路径")
            files[f"exports/{rid}.h5"] = [h, n]
        return {
            "schema": cx.execute("PRAGMA user_version").fetchone()[0],
            "files": files,
            "database": sha(db),
        }


def verify(folder):
    m = json.loads(safe(folder, "backup-manifest.json").read_text(encoding="utf8"))
    db = safe(folder, "lab.sqlite")
    check(m["database"] == sha(db) and inventory(db) == m, "备份清单与数据库不符")
    for name, (h, n) in m["files"].items():
        p = safe(folder, name)
        check(p.stat().st_size == n and sha(p) == h, "备份文件校验失败 · " + name)
    return m


def copy_files(root, stage, m):
    for name in m["files"]:
        out = stage / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(safe(root, name), out)
    (stage / "backup-manifest.json").write_text(encode(m), encoding="utf8")
    verify(stage)


def backup(root, dest=None):
    store = Store(root)
    original = safe(store.root, "lab.sqlite")
    dest = dest or store.root / "backups" / uid()
    check(not dest.exists(), "目标目录已存在")
    store.acquire()
    try:
        stage = dest.with_name(dest.name + "." + uid() + ".partial")
        stage.mkdir(parents=True)
        stage = stage.resolve()
        out = stage / "lab.sqlite"
        with (
            closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(out)) as dst,
        ):
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        m = inventory(out)
        copy_files(store.root, stage, m)
        check(not dest.exists(), "目标目录已存在")
        os.rename(stage, dest)
        return dest
    finally:
        store.close()


def restore(folder, dest):
    check(
        not dest.exists() and not dest.resolve().is_relative_to(folder.resolve()),
        "请恢复到独立的新目录",
    )
    m = verify(folder)
    stage = dest.with_name(dest.name + "." + uid() + ".partial")
    stage.mkdir(parents=True)
    stage = stage.resolve()
    shutil.copyfile(folder / "lab.sqlite", stage / "lab.sqlite")
    copy_files(folder, stage, m)
    store = Store(stage)
    store.start()
    try:
        with store.transaction(True) as cx:
            cx.execute("DELETE FROM client_session")
            cx.execute("UPDATE invitation SET expires_at=0 WHERE used_at IS NULL")
            for table in ("node", "client"):
                cx.execute(
                    f"UPDATE {table} SET revoked_at=?,version=version+1 WHERE revoked_at IS NULL",
                    (now(),),
                )
            emit(cx, "hub.restored", store.epoch, 1, database=m["database"])
            check(
                cx.execute("PRAGMA foreign_key_check").fetchone() is None,
                "恢复外键异常",
            )
            check(
                cx.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok",
                "恢复完整性异常",
            )
    finally:
        store.close()
    (stage / "backup-manifest.json").rename(stage / "restored-from.json")
    check(not dest.exists(), "目标目录已存在")
    os.rename(stage, dest)
    return dest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("backup", "verify", "restore"))
    cli.add_argument("source", type=lambda s: Path(s).resolve())
    cli.add_argument("--dest", type=lambda s: Path(s).resolve())
    args = cli.parse_args()
    if args.action == "backup":
        print(backup(args.source, args.dest))
    elif args.action == "verify":
        report = verify(args.source)
        print("OK", report["schema"], len(report["files"]), report["database"])
    else:
        if not args.dest:
            cli.error("请指定 --dest")
        print(restore(args.source, args.dest))
