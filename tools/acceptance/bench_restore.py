"""R01 offline rehearsal. Read only the given backup, never attach boards or run a Hub."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import h5py
import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from csi_lab import (
    __version__,
    archive,
    calibration,
    coverage,
    maintenance,
    objects,
    processing,
    reader,
)
from csi_lab.frames import index_events
from csi_lab.http import find
from csi_lab.maintenance import check
from csi_lab.matrix import radio_key
from csi_lab.store import Store, digest, encode, one, rows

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
    "annotation",
    "session",
    "wiring",
    "device_check",
    "recycle",
    "saved_filter",
)
KEYS = {
    **{name: name + "_id" for name in TABLES},
    "selection": "dataset_id,package_id",
    "asset_usage": "asset_id,owner_type,owner_id,purpose",
    "hidden": "kind,entity_id",
    "data_protection": "kind,entity_id",
    "task_rx": "task_id,role",
    "plan_station": "plan_version_id,station_id",
    "station_rx": "plan_version_id,station_id,role",
    "session_device": "session_id,device_id",
    "chunk": "item_id,chunk_no",
    "item_end": "item_id",
    "review_quality": "review_id,item_id",
    "run_trace": "run_id",
    "item_trace": "item_id",
    "queue_visit": "visit_id",
    "queue_line": "line_id",
    "queue_attempt": "attempt_id",
}


def check_queue(cx):
    # Each foreign key may be valid even when the wrong task or run was bound.
    mismatch = cx.execute(
        """SELECT l.line_id FROM queue_line l
        JOIN queue q USING(queue_id)
        JOIN plan_version p USING(plan_version_id)
        JOIN station s ON s.station_id=l.station_id
        JOIN task t ON t.task_id=l.task_id
        LEFT JOIN queue_attempt a USING(line_id)
        LEFT JOIN run r ON r.run_id=a.run_id
        WHERE t.job_id!=q.job_id OR p.task_id!=l.task_id OR s.task_id!=l.task_id
        OR (a.run_id IS NOT NULL AND (r.station_id!=l.station_id
            OR r.plan_version_id!=l.plan_version_id OR r.session_id IS NOT a.session_id))
        LIMIT 1"""
    ).fetchone()
    if mismatch:
        raise ValueError("联合队列与任务、站次或录制不符 · " + mismatch[0])


def snapshot(cx):
    """Compare the source with both starts, including references without SQL FKs."""
    present = {
        r[0] for r in cx.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }
    if "queue_line" in present:
        check_queue(cx)
    legacy = not any(r[1] == "leg" for r in cx.execute("PRAGMA table_info(run)"))
    counts = dict.fromkeys(KEYS, 0)
    keys = sha256()
    refs = sha256()
    for name, columns in KEYS.items():
        if name not in present:
            continue
        for row in cx.execute(f"SELECT {columns} FROM {name} ORDER BY {columns}"):
            counts[name] += 1
            keys.update(encode([name, *row]).encode())
        if name in (
            "recycle",
            "hidden",
            "data_protection",
            "selection",
            "release",
            "task_rx",
            "plan_station",
            "station_rx",
            "session_device",
            "review_quality",
            "annotation",
            "chunk",
            "item_end",
            "queue_visit",
            "queue_line",
            "queue_attempt",
        ):
            for row in cx.execute(f"SELECT * FROM {name} ORDER BY {columns}"):
                extra = ["DL"] if legacy and name == "queue_line" else []
                refs.update(encode([name, *row, *extra]).encode())
    if "hidden" not in present:
        # Old versions had no recycle bin. Keep compatibility views in the
        # read-only source connection's temporary schema, never in the backup.
        for name in ("scene_version", "job", "task", "station", "run", "package"):
            cx.execute(f"CREATE TEMP VIEW visible_{name} AS SELECT * FROM main.{name}")
    base = coverage.BASE.format(where="")
    if legacy:
        # Before schema 17 every station had only the downlink group.
        base = base.replace("DISTINCT r.leg", "DISTINCT 'DL'")
    cells = rows(
        cx,
        base
        + """SELECT job_id,task_id,plan_version_id,station_id,state,passed,reviews,recordings
           FROM cells ORDER BY job_id,task_id,station_id""",
    )
    return {
        "primary_keys": counts,
        "keys_digest": keys.hexdigest(),
        "references_digest": refs.hexdigest(),
        "coverage_digest": digest(encode(cells)),
    }


def replay_index(cx, pkg, manifest, lanes):
    pid = pkg["package_id"]
    run = one(cx, "SELECT * FROM run WHERE run_id=?", pkg["run_id"])
    session = find(cx, "session", run["session_id"])
    check(
        all(
            manifest["run"][k] == run[k]
            for k in ("run_id", "session_id", "station_id", "target_count")
        )
        and manifest["session"]["session_id"] == session["session_id"]
        and manifest["session"]["config"] == session["config"],
        "归档任务或录制参数不符 · " + pid,
    )
    cfg = json.loads(session["config"])
    check(set(lanes) == {b["role"] for b in cfg["rx"]}, "归档角色不符 · " + pid)
    args = {k: cfg[k] for k in ("channel", "secondary", "fmt", "length")}
    try:
        return index_events(lanes, target=run["target_count"], **args)
    except ValueError:
        # An interrupted archive may deliberately have no usable events.
        check(
            pkg["status"] == "incomplete"
            and manifest["errors"].get("$index") == "AMBIGUOUS",
            "归档事件有歧义 · " + pid,
        )
        empty = index_events({r: [] for r in lanes}, target=run["target_count"], **args)
        for role, lane in lanes.items():
            empty["excluded"][role] = [
                {"source_index": f.source_index, "reason": "ambiguous"} for f in lane
            ]
        return empty


def read_packages(store, cx):
    # Public endpoints deliberately hide recycled rows. Check the physical
    # archives here without restoring a batch or changing its visibility.
    frames = indexes = selected = matched = 0
    for pkg in cx.execute("SELECT * FROM package"):
        pid = pkg["package_id"]
        check(
            pkg["manifest_asset_id"] and pkg["index_asset_id"],
            "归档缺少清单或索引 · " + pid,
        )
        lanes = {}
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
        items = rows(cx, "SELECT * FROM item WHERE package_id=? ORDER BY role", pid)
        frozen_items = {i["role"]: i for i in manifest["items"]}
        check(
            len(frozen_items) == len(manifest["items"]) == len(items)
            and set(frozen_items)
            == set(manifest["chunks"])
            == {i["role"] for i in items},
            "归档角色或清单不完整 · " + pid,
        )
        for item in items:
            role = item["role"]
            chunks = archive.chunks(cx, item["item_id"])
            fields = (
                "sha256",
                "chunk_no",
                "source_index",
                "record_count",
                "size_bytes",
            )
            check(
                all(
                    item[k] == frozen_items[role][k]
                    for k in (
                        "item_id",
                        "device_id",
                        "package_id",
                        "location_id",
                        "record_count",
                        "chunk_count",
                    )
                )
                and item["chunk_count"] == len(chunks)
                and [{k: b[k] for k in fields} for b in chunks]
                == manifest["chunks"][role],
                "归档链路或块不符 · " + item["item_id"],
            )
            lane = archive.read_lane(store, chunks)
            check(len(lane) == item["record_count"], "帧数不符 · " + item["item_id"])
            lanes[role] = lane
            frames += len(lane)
        check(
            replay_index(cx, pkg, manifest, lanes) == index, "重算事件索引不符 · " + pid
        )
        for item in items:
            valid = item["record_count"] - len(index["excluded"][item["role"]])
            check(
                item["valid_count"] == valid
                and item["unmatched_count"] == valid - index["matched"],
                "有效或未配对计数不符 · " + item["item_id"],
            )
        selected += index["selected"]
        matched += index["matched"]
    return {
        "frames_read": frames,
        "indexes_read": indexes,
        "selected_events": selected,
        "matched_events": matched,
    }


def replay_cell(store, cx, f, group, cell, spec):
    """Reconstruct values with the release's embedded template, never the live CSV."""
    pid = cell["package_id"]
    rec = one(
        cx,
        """SELECT p.*,r.station_id FROM package p JOIN run r USING(run_id)
        JOIN review v USING(package_id) WHERE v.review_id=? AND p.package_id=? AND v.decision='accepted'""",
        cell["review_id"],
        pid,
    )
    check(rec and rec["station_id"] == cell["station_id"], "历史发布来源不符 · " + pid)
    asset = find(cx, "asset", rec["manifest_asset_id"])
    check(asset["sha256"] == cell["manifest_sha256"], "发布清单摘要不符 · " + pid)
    manifest = json.loads(objects.load(store, asset))
    index = json.loads(objects.load(store, find(cx, "asset", rec["index_asset_id"])))
    cfg = json.loads(manifest["session"]["config"])
    check(
        radio_key(cfg) == {"direction": "DL", **group["config"]},
        "发布配置不符 · " + pid,
    )
    recipe = processing.Recipe.model_validate(spec["recipe"])
    k, hz = processing.axis(cfg)
    factor = None
    if recipe.processing.template:
        key = calibration.family(calibration.archived_tx(manifest))
        check(key == cell.get("template_family", "s31"), "发布模板类型不符 · " + pid)
        factor = reader.embedded_correction(reader.child(f, "processing"), pid, k, key)
    events = [e for e in index["events"] if e["window_no"]][
        recipe.first - 1 : recipe.last
    ]
    raw, processed = {}, {}
    for role in cell.get("roles", spec["roles"]):
        item = next(i for i in manifest["items"] if i["role"] == role)
        frames = archive.read_lane(store, archive.chunks(cx, item["item_id"]))
        excluded = {e["source_index"] for e in index["excluded"][role]}
        valid = [x for x in frames if x.source_index not in excluded]
        raw[role] = (item["item_id"], valid, processing.decode(valid, cfg))
        selected = [frames[e["source_index"][role]] for e in events]
        processed[role], _ = processing.process(
            processing.decode(selected, cfg), k, recipe.processing, factor
        )
    values, choice = processing.represent(processed, recipe)
    return raw, values, [events[i] for i in choice["indices"]], hz


def check_link(path, meta, cell, role, pos, raw, values, events, hz):
    gid = cell["group_id"]
    item_id, frames, samples = raw
    label = f"{cell['package_id']} · {role}"
    step = reader.LIMIT // len(hz)
    offsets = {frame.source_index: i for i, frame in enumerate(frames)}
    chosen = [e["source_index"][role] for e in events]
    raw_rows = [offsets[i] for i in chosen]
    for signal, array in (("raw", samples), ("processed", values)):
        axis = "event" if signal == "raw" else "snapshot"
        for start in range(0, len(array), step):
            end = min(start + step, len(array))
            ranges = (
                {axis: [start, end]}
                if axis == "event" or axis in meta["groups"][gid]["axes"]
                else {}
            )
            q = reader.Slice(group_id=gid, signal=signal, indices=pos, ranges=ranges)
            part = reader.read_slice(path, meta, q)
            src = part["provenance"]
            check(
                src["package_id"] == cell["package_id"]
                and src["role"] == role
                and src["item"]["item_id"] == item_id
                and src["item"]["role"] == role
                and src["review"]["review_id"] == cell["review_id"]
                and src["manifest_sha256"] == cell["manifest_sha256"]
                and src["raw_count"] == len(frames)
                and np.array_equal(part["frequencies_hz"], hz),
                "H5 链路来源不符 · " + label,
            )
            if "source_indices" in src:
                check(
                    src["source_indices"] == chosen and src["contributors"] == raw_rows,
                    "H5 选包下标不符 · " + label,
                )
            if signal == "raw":
                for key in ("source_index", "seq", "tx_us", "rssi", "drops"):
                    check(
                        src[key] == [getattr(x, key) for x in frames[start:end]],
                        f"H5 原始帧 {key} 不符 · " + label,
                    )
            z = np.asarray(part["real"]) + 1j * np.asarray(part["imag"])
            expected = array[start:end].ravel()
            check(
                all(part["valid_mask"])
                and all(part["tone_mask"])
                and z.shape == expected.shape
                and (
                    np.array_equal(z, expected)
                    if signal == "raw"
                    else np.allclose(z, expected, rtol=1e-6, atol=1e-6)
                ),
                f"H5 {signal} 数值或掩码不符 · " + label,
            )


def read_releases(store, cx):
    count = links = raw_rows = result_rows = 0
    for rid, snapshot_json in cx.execute(
        "SELECT release_id,snapshot FROM release JOIN work USING(work_id) WHERE state='ready'"
    ):
        path = maintenance.safe(store.root, f"exports/{rid}.h5")
        meta = reader.describe(path)
        snap = json.loads(snapshot_json)
        spec = snap["spec"]
        roles = spec["roles"]
        check(set(snap["groups"]) == set(meta["groups"]), "H5 信号组不符 · " + rid)
        with h5py.File(path, "r") as f:
            for gid, group in snap["groups"].items():
                g = meta["groups"][gid]
                check(
                    g["roles"] == roles and g["axes"] == group["axes"],
                    "H5 角色或轴不符 · " + gid,
                )
                for n, cell in enumerate(group["cells"]):
                    check(cell["group_id"] == gid, "H5 链路组不符 · " + gid)
                    raw, values, events, hz = replay_cell(
                        store, cx, f, group, cell, spec
                    )
                    lanes = cell.get("roles", roles)
                    for di, role in enumerate(lanes):
                        pos = {
                            "sample": cell["row"],
                            "bs" if "bs" in g["axes"] else "tx": cell["column"],
                        }
                        if spec["layout"] == "independent":
                            pos = {"link": n * len(lanes) + di}
                        elif len(lanes) > 1:
                            pos["role"] = di
                        check_link(
                            path,
                            meta,
                            cell,
                            role,
                            pos,
                            raw[role],
                            values[role],
                            events,
                            hz,
                        )
                        links += 1
                        raw_rows += len(raw[role][1])
                        result_rows += len(values[role])
        count += 1
    return {
        "releases_read": count,
        "h5_links": links,
        "h5_raw_rows": raw_rows,
        "h5_result_rows": result_rows,
    }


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
            return {
                "schema": cx.execute("PRAGMA user_version").fetchone()[0],
                **state,
                **read_packages(store, cx),
                **read_releases(store, cx),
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("backup", type=Path)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    print(encode(run(args.backup.resolve(), args.new_directory.resolve())))


if __name__ == "__main__":
    main()
