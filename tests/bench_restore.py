"""R01 offline rehearsal. Read only the given backup, never attach boards or run a Hub."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from csi_lab import __version__, archive, coverage, maintenance, packages
from csi_lab.store import Store, digest, encode, rows

TABLES = (
    "project",
    "scene_version",
    "job",
    "task",
    "plan_version",
    "station",
    "package",
    "item",
    "asset",
    "release",
    "device",
    "review",
)


def ids(cx):
    return {
        table: [r[0] for r in cx.execute(f"SELECT {table}_id FROM {table} ORDER BY 1")]
        for table in TABLES
    }


def inspect(root, expected):
    store = Store(root)
    store.start()
    try:
        with store.transaction() as cx:
            assert cx.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not cx.execute("PRAGMA foreign_key_check").fetchall()
            assert ids(cx) == expected
            stats = [
                coverage.totals(cx, job_id=key)
                for (key,) in cx.execute(
                    "SELECT job_id FROM visible_job ORDER BY job_id"
                )
            ]
            items = rows(cx, "SELECT item_id,record_count FROM item")
            frames = 0
            for item in items:
                lane = archive.read_lane(store, archive.chunks(cx, item["item_id"]))
                assert len(lane) == item["record_count"]
                frames += len(lane)
            groups = 0
            for p in rows(
                cx,
                "SELECT package_id FROM visible_package WHERE index_asset_id IS NOT NULL",
            ):
                index = packages.index_for(store, cx, p["package_id"])
                assert "events" in index
                groups += 1
            return {
                "schema": cx.execute("PRAGMA user_version").fetchone()[0],
                "primary_keys": {k: len(v) for k, v in expected.items()},
                "keys_digest": digest(encode(expected)),
                "coverage_digest": digest(encode(stats)),
                "frames_read": frames,
                "indexes_read": groups,
            }
    finally:
        store.close()


def run(folder, dest):
    old = maintenance.verify(folder)
    with closing(
        sqlite3.connect(
            (folder / "lab.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True
        )
    ) as cx:
        before = ids(cx)
    maintenance.restore(folder, dest)
    first = inspect(dest, before)
    assert inspect(dest, before) == first
    for name, (sha, size) in old["files"].items():
        path = maintenance.safe(dest, name)
        assert path.stat().st_size == size and maintenance.sha(path) == sha
    assert maintenance.verify(folder) == old
    return {
        "build": __version__,
        "from": old["schema"],
        "files_checked": len(old["files"]),
        "reopened": True,
        **first,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("backup", type=Path)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    print(encode(run(args.backup.resolve(), args.new_directory.resolve())))
