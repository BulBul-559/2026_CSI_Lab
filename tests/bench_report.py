"""Read-only comparison of bench_pull archives. Never opens a board port.
Use --select with a series name or one or more unique experiment prefixes.
"""

import argparse
import json
import math
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from csi_lab import archive, objects
from csi_lab.frames import Frame, index_events
from csi_lab.readout import CHECK, HEADER, Window
from csi_lab.store import one, rows
from modes import HEAD
from transport import unpack_frame


def wire(buf):
    return buf + CHECK.pack(zlib.crc32(buf))


def replay(frame, peer, gen, count):
    """Rebuild a C5 record from all stored source data, retaining original timing."""
    idx = frame.source_index
    raw = wire(
        HEAD.pack(
            b"C5IQ",
            gen,
            frame.seq,
            frame.tx_us,
            frame.drops,
            len(frame.qi),
            frame.fmt,
            frame.ch,
            frame.secondary,
            frame.invalid,
            frame.rssi,
        )
        + bytes([frame.noise_floor & 255])
        + frame.qi
    )
    baseline = unpack_frame(bytes.fromhex(raw.hex()), gen)
    for version in (2, 3):
        start = idx if version == 2 else idx // 16 * 16
        req = Window(
            version, gen, peer, count, 1228, start, 1 << (idx - start), idx + 1
        )
        packet = wire(
            HEADER.pack(
                b"CSB2",
                version,
                peer,
                0,
                1,
                gen,
                idx + 1,
                start,
                idx,
                count,
                1228,
                len(raw),
            )
            + raw
        )
        k, row = req.parse(packet)
        if row != baseline or Frame.from_wire(k, row, frame.arrival_mono_us) != frame:
            raise ValueError(f"lane {peer} index {idx} differs")
    return Frame.from_wire(idx, baseline, frame.arrival_mono_us)


def verify(root, d):
    t = d["trace"]
    ref = d["verified"]
    store = SimpleNamespace(root=root.resolve())
    path = store.root / "lab.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as cx:
        cx.row_factory = sqlite3.Row
        lanes = {}
        for item in rows(
            cx, "SELECT * FROM item WHERE package_id=? ORDER BY role", t["package_id"]
        ):
            r = item["role"]
            data = archive.read_lane(store, archive.chunks(cx, item["item_id"]))
            if len(data) != ref["counts"][r] or item["record_count"] != len(data):
                raise ValueError("record count")
            lanes[r] = [
                replay(frame, {"A": 0, "B": 1}[r], t["frame_epoch"], len(data))
                for frame in data
            ]
        package = one(cx, "SELECT * FROM package WHERE package_id=?", t["package_id"])
        assets = {}
        for name in ["index", "manifest"]:
            asset = one(
                cx, "SELECT * FROM asset WHERE asset_id=?", package[name + "_asset_id"]
            )
            if asset["sha256"] != ref[name + "_sha256"]:
                raise ValueError(name)
            assets[name] = json.loads(objects.load(store, asset))
        actual = index_events(
            lanes,
            target=d["count"],
            **{k: t["config"][k] for k in ("channel", "secondary", "fmt", "length")},
        )
        if (
            actual != assets["index"]
            or actual["matched"] != ref["matched"]
            or actual["selected"] != d["count"]
            or assets["manifest"]["index_sha256"] != ref["index_sha256"]
        ):
            raise ValueError("formal window or manifest")
    return sum(map(len, lanes.values()))


def report(path, check=True):
    d = json.loads(path.read_text(encoding="utf8"))
    v = d.get("verified") or {}
    t = d.get("trace") or {}
    a = next((x["transfer"] for x in t.get("agents", []) if x.get("transfer")), {})
    f = a.get("driver", {})
    rec = {
        "run": d["id"][:13],
        "path": d["path"],
        "period": d["period"],
        "count": d["count"],
        "rx": d["rx"],
        "channel": d["channel"],
        "mode": d["mode"],
        "protocol": f.get("protocol"),
        "window": f.get("window"),
        "warmup": d.get("warmup", False),
        "error": d.get("error"),
        "drain_ms": t.get("drain_ms"),
        "retries": f.get("retries"),
        "upload_peak": a.get("upload_peak"),
        "cpu_ms": round(a.get("process_cpu_ns", 0) / 1e6),
        "frames": sum(v.get("counts", {}).values()),
        "matched": v.get("matched"),
        "selected": v.get("selected"),
        "payload": v.get("payload_bytes"),
        "steps": len(d.get("progress", [])),
    }
    if rec["error"]:
        return rec
    if (
        rec["selected"] != d["count"]
        or t.get("state") != "completed"
        or rec["drain_ms"] is None
    ):
        rec["error"] = "no verified result"
    elif d["count"] == 1024 and d["rx"] == "double" and rec["frames"] < 2400:
        rec["error"] = "workload below 2400"
    elif check:
        try:
            rec["replayed"] = verify(path.parent, d)
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            rec["error"] = "replay: " + str(exc)
    return rec


def summarize(data):
    groups = defaultdict(list)
    for r in data:
        key = tuple(
            r[k]
            for k in (
                "path",
                "period",
                "count",
                "rx",
                "channel",
                "mode",
                "protocol",
                "window",
            )
        )
        groups[key].append(r)
    output = []
    for combo, samples in groups.items():
        runs = [r for r in samples if not r["warmup"]]
        times = sorted(r["drain_ms"] for r in runs if not r["error"])

        def percentile(p, times=times):
            return round(times[math.ceil(p * len(times)) - 1], 2) if times else None

        output.append(
            {
                "cell": combo,
                "attempts": len(runs),
                "success": len(times),
                "warmups": len(samples) - len(runs),
                "p50_ms": percentile(0.5),
                "p95_ms": percentile(0.95) if len(times) >= 30 else None,
                "max_ms": percentile(1),
                "bad": [r["run"] for r in runs if r["error"]],
            }
        )
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--select", nargs="+", required=True)
    args = parser.parse_args()
    found = set()
    records = []
    for path in sorted(Path("lab-backups/bench").glob("*/report.json")):
        d = json.loads(path.read_text(encoding="utf8"))
        selected = [
            v for v in args.select if d.get("series") == v or d["id"].startswith(v)
        ]
        if not selected:
            continue
        if d.get("visit") or not d.get("capture"):
            parser.error("请选择单次录制报告")
        found.update(selected)
        records.append(report(path))
    if set(args.select) - found:
        parser.error("实验编号或分组不存在")
    print(
        json.dumps(
            {"samples": records, "summary": summarize(records)},
            ensure_ascii=False,
            indent=2,
        )
    )
    if any(s["error"] for s in records):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
