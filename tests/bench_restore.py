"""R01 offline rehearsal. Read only the given backup, never attach boards or run a Hub."""

import argparse
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from csi_lab import __version__, archive, coverage, maintenance, objects, reader
from csi_lab.http import find
from csi_lab.maintenance import check
from csi_lab.store import Store, digest, encode, rows

TABLES = (
    "project",
    "scene_version",
    "job",
    "location",
    "tx_site",
    "task",
    "plan_version",
    "station",
    "run",
    "package",
    "item",
    "asset",
    "dataset",
    "release",
    "device",
    "review",
    "quality",
    "queue",
    "recycle",
    "saved_filter",
)
KEYS = {
    **{name: name + "_id" for name in TABLES},
    "selection": "dataset_id,package_id",
    "asset_usage": "asset_id,owner_type,owner_id,purpose",
    "hidden": "kind,entity_id",
    "data_protection": "kind,entity_id",
}


def snapshot(cx):
    """Compare the source with both starts, including references without SQL FKs."""
    present = {
        r[0] for r in cx.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }
    keys = {}
    refs = sha256()
    for name, columns in KEYS.items():
        keys[name] = []
        if name not in present:
            continue
        for row in cx.execute(f"SELECT {columns} FROM {name} ORDER BY {columns}"):
            keys[name].append(tuple(row))
        if name in ("recycle", "hidden", "data_protection", "selection", "release"):
            for row in cx.execute(f"SELECT * FROM {name} ORDER BY {columns}"):
                refs.update(encode([name, *row]).encode())
    if "hidden" not in present:
        # Old versions had no recycle bin. Keep compatibility views in the
        # read-only source connection's temporary schema, never in the backup.
        for name in ("scene_version", "job", "task", "station", "run", "package"):
            cx.execute(f"CREATE TEMP VIEW visible_{name} AS SELECT * FROM main.{name}")
    cells = rows(
        cx,
        coverage.BASE.format(where="")
        + """SELECT job_id,task_id,plan_version_id,station_id,state,passed,reviews,recordings
           FROM cells ORDER BY job_id,task_id,station_id""",
    )
    return {
        "primary_keys": {name: len(values) for name, values in keys.items()},
        "keys_digest": digest(encode(keys)),
        "references_digest": refs.hexdigest(),
        "coverage_digest": digest(encode(cells)),
    }


def read_packages(store, cx):
    # Public endpoints deliberately hide recycled rows. Check the physical
    # archives here without restoring a batch or changing its visibility.
    frames = indexes = 0
    for pkg in cx.execute("SELECT * FROM package"):
        pid = pkg["package_id"]
        manifest = None
        if pkg["manifest_asset_id"] or pkg["index_asset_id"]:
            manifest_asset = find(cx, "asset", pkg["manifest_asset_id"])
            manifest = json.loads(objects.load(store, manifest_asset))
            index_asset = find(cx, "asset", pkg["index_asset_id"])
            index = json.loads(objects.load(store, index_asset))
            check(
                manifest["package_id"] == pid
                and manifest["index_sha256"] == index_asset["sha256"]
                and index["matched"] == pkg["matched"]
                and "events" in index,
                "归档清单或索引不符 · " + pid,
            )
            indexes += 1
        for item in cx.execute("SELECT * FROM item WHERE package_id=?", (pid,)):
            chunks = archive.chunks(cx, item["item_id"])
            if manifest:
                frozen = manifest["chunks"][item["role"]]
                check(
                    [b["sha256"] for b in chunks] == [b["sha256"] for b in frozen],
                    "归档块不符 · " + item["item_id"],
                )
            lane = archive.read_lane(store, chunks)
            check(len(lane) == item["record_count"], "帧数不符 · " + item["item_id"])
            frames += len(lane)
    return frames, indexes


def read_releases(store, cx):
    count = 0
    for rid, snapshot_json in cx.execute(
        "SELECT release_id,snapshot FROM release JOIN work USING(work_id) WHERE state='ready'"
    ):
        path = maintenance.safe(store.root, f"exports/{rid}.h5")
        meta = reader.describe(path)
        snap = json.loads(snapshot_json)
        check(set(snap["groups"]) == set(meta["groups"]), "H5 信号组不符 · " + rid)
        for gid, group in snap["groups"].items():
            if not group["cells"]:
                continue
            # Frozen references are JSON, so SQLite's foreign_key_check cannot
            # validate their source and review after a draft is edited.
            for cell in group["cells"]:
                source = cx.execute(
                    """SELECT a.sha256 FROM review r JOIN package p USING(package_id)
                       JOIN asset a ON a.asset_id=p.manifest_asset_id
                       WHERE r.review_id=? AND r.package_id=?""",
                    (cell["review_id"], cell["package_id"]),
                ).fetchone()
                check(
                    source and source[0] == cell["manifest_sha256"],
                    "历史发布来源不符 · " + rid,
                )
            # Read a real occupied cell per group. Index zero can be missing.
            cell = group["cells"][0]
            indices = (
                {"link": 0}
                if "link" in meta["groups"][gid]["axes"]
                else {"sample": cell["row"], "tx": cell["column"]}
            )
            for signal in ("raw", "processed"):
                req = reader.Slice(group_id=gid, signal=signal, indices=indices)
                source = reader.read_slice(path, meta, req)["provenance"]
                check(
                    source["package_id"] == cell["package_id"]
                    and source["review"]["review_id"] == cell["review_id"],
                    "H5 数据来源不符 · " + rid,
                )
        count += 1
    return count


def inspect(root, expected):
    store = Store(root)
    store.start()
    try:
        with store.transaction() as cx:
            check(
                cx.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                "恢复完整性异常",
            )
            check(not cx.execute("PRAGMA foreign_key_check").fetchall(), "恢复外键异常")
            state = snapshot(cx)
            for field in expected:
                check(state[field] == expected[field], "源库和恢复副本不符 · " + field)
            frames, groups = read_packages(store, cx)
            return {
                "schema": cx.execute("PRAGMA user_version").fetchone()[0],
                **state,
                "frames_read": frames,
                "indexes_read": groups,
                "releases_read": read_releases(store, cx),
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
        cx.row_factory = sqlite3.Row
        before = snapshot(cx)
    maintenance.restore(folder, dest)
    first = inspect(dest, before)
    check(inspect(dest, before) == first, "恢复副本重开后结果不符")
    for name, (sha, size) in old["files"].items():
        path = maintenance.safe(dest, name)
        check(
            path.stat().st_size == size and maintenance.sha(path) == sha,
            "恢复文件校验失败 · " + name,
        )
    check(maintenance.verify(folder) == old, "源备份发生变化")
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
