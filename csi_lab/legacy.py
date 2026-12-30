"""Offline import into quarantine. Old tasks may contain multiple radio configurations."""

import json
import sqlite3
import zlib
from argparse import ArgumentParser
from pathlib import Path

from . import frames, objects
from .store import Store, digest, emit, encode, now, one, uid

FIELDS = [
    "seq",
    "tx_us",
    "fmt",
    "bytes",
    "ch",
    "secondary",
    "rssi",
    "invalid",
    "qi_base64",
    "drops",
    "noise_floor",
]


def decode(raw):
    stream = zlib.decompressobj()
    data = stream.decompress(raw, 16 * 1024 * 1024)
    if not stream.eof or stream.unused_data:
        raise ValueError("旧档案损坏或解压结果超过上限")
    return json.loads(data)


def records(source):
    db = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        hub = db.execute("SELECT uid FROM identity WHERE id=1").fetchone()[0]
        tasks = {
            row[0]: row[1:]
            for row in db.execute("SELECT id,name,bs,created FROM tasks")
        }
        for point, status, meta, raw in db.execute(
            "SELECT id,status,meta,raw FROM points ORDER BY id"
        ):
            info = json.loads(meta)
            events = decode(raw)
            if (
                info["task"] not in tasks
                or not 1 <= len(events) <= 5000
                or len(events) != info["n"]
            ):
                raise ValueError(f"旧测点 {point} 的任务或帧数不一致")
            archive = {
                "version": 1,
                "hub": hub,
                "id": point,
                "meta": info,
                "fields": FIELDS,
                "frames": events,
            }
            yield status, tasks[info["task"]], archive
    finally:
        db.close()


def convert(archive):
    from .hardware.protocol import expected

    radio = archive["meta"]["radio"]
    fmt, length = expected(radio["mode"], radio["force"])
    lanes = {str(i): [] for i in radio["rx"]}
    if not lanes or not length:
        raise ValueError("旧配置不支持 CSI")
    for index, row in enumerate(archive["frames"]):
        if set(lanes) != row.keys():
            raise ValueError("旧接收路缺失")
        for role, data in row.items():
            lanes[role].append(frames.Frame.from_wire(index, data))
    matching = frames.index_events(
        lanes,
        target=len(archive["frames"]),
        channel=radio["ch"],
        fmt=fmt,
        length=length,
    )
    if matching["matched"] != len(archive["frames"]):
        raise ValueError("旧同包结果不能复现")
    return matching, lanes


def stage(store, source, *, commit=False):
    if Path(source).resolve() == store.root / "lab.sqlite":
        raise ValueError("必须指定独立的旧库副本")
    batch = uid()
    pending = []
    hashes = []
    summary = {
        "records": 0,
        "existing": 0,
        "saved": 0,
        "review": 0,
        "events": 0,
        "groups": {},
    }
    for status, task, archive in records(source):
        hub = archive["hub"]
        point = archive["id"]
        info = archive["meta"]
        radio = info["radio"]
        group = encode(
            [
                info["task"],
                radio["src"],
                radio["ch"],
                radio["mode"],
                radio["force"],
                radio["period"],
                radio["rx"],
                radio.get("path"),
                radio.get("cache", []),
            ]
        )
        checksum = digest(encode([status, task, archive]))
        hashes.append(checksum)
        index, lanes = convert(archive)
        summary["records"] += 1
        summary[status] += 1
        summary["events"] += index["matched"]
        summary["groups"][group] = summary["groups"].get(group, 0) + 1
        with store.transaction() as cx:
            old = one(
                cx,
                "SELECT source_hash FROM legacy_record WHERE hub_uid=? AND point_id=?",
                hub,
                point,
            )
        if old:
            if old["source_hash"] != checksum:
                raise ValueError(f"旧测点 {point} 同号异内容，停止导入")
            summary["existing"] += 1
            continue
        if not commit:
            continue
        refs = []

        def save(content, kind, refs=refs):
            obj = objects.install(
                store,
                content,
                "application/x-csb1" if kind == "chunk" else "application/json",
            )
            refs.append((obj, kind))
            return obj.sha256

        manifest = {
            "version": 1,
            "legacy_task": task,
            "coverage": "paired_only",
            "missing": [
                "scene_version_id",
                "placement_confirmation",
                "unmatched_frames",
            ],
            "index": save(encode(index).encode(), "index"),
            "items": {},
        }
        for role, lane in lanes.items():
            manifest["items"][role] = [
                save(frames.pack(lane[i : i + 256]), "chunk")
                for i in range(0, len(lane), 256)
            ]
        save(encode(archive).encode(), "archive")
        save(encode(manifest).encode(), "manifest")
        pending.append((hub, point, info["task"], status, checksum, group, refs))
    summary["added"] = len(pending)
    if pending:
        with store.transaction(True) as cx:
            cx.execute(
                "INSERT INTO import_batch VALUES(?,?,?,?,?)",
                (batch, pending[0][0], digest(encode(hashes)), now(), encode(summary)),
            )
            for hub, point, task_id, status, checksum, group, refs in pending:
                ident = uid()
                ids = {
                    kind: objects.register(cx, obj, "legacy_record", ident, kind)
                    for obj, kind in refs
                }
                cx.execute(
                    """INSERT INTO legacy_record(legacy_record_id,batch_id,hub_uid,point_id,task_id,source_status,
                            source_hash,archive_asset_id,manifest_asset_id,group_key) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        ident,
                        batch,
                        hub,
                        point,
                        task_id,
                        status,
                        checksum,
                        ids["archive"],
                        ids["manifest"],
                        group,
                    ),
                )
            emit(cx, "legacy.staged", batch, 1, count=len(pending))
    return summary


def verify(store):
    with store.transaction() as cx:
        records_by_id = cx.execute(
            "SELECT legacy_record_id FROM legacy_record"
        ).fetchall()
        for record in records_by_id:
            refs = cx.execute(
                """SELECT a.*,u.purpose FROM asset a JOIN asset_usage u USING(asset_id)
                WHERE owner_type='legacy_record' AND owner_id=?""",
                (record[0],),
            ).fetchall()
            by_hash = {r["sha256"]: r for r in refs}
            by_kind = {r["purpose"]: r for r in refs}
            manifest = json.loads(objects.load(store, by_kind["manifest"]))
            archive = json.loads(objects.load(store, by_kind["archive"]))
            index, lanes = convert(archive)
            if json.loads(objects.load(store, by_hash[manifest["index"]])) != index:
                raise ValueError("归档索引不一致")
            for role, lane in lanes.items():
                actual = [
                    f
                    for sha in manifest["items"][role]
                    for f in frames.unpack(objects.load(store, by_hash[sha]))
                ]
                if actual != lane:
                    raise ValueError("实收帧回读不一致")
    return len(records_by_id)


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--commit", action="store_true")
    args = cli.parse_args()
    db = Store(args.root)
    db.start()
    try:
        report = stage(db, args.source, commit=args.commit)
        report["verified"] = verify(db)
        print(encode(report))
    finally:
        db.close()
