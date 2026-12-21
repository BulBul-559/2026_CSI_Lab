"""Read-only comparison of bench_range archives. Never opens a board port.
Use --select with a series name or one or more unique experiment prefixes.
Use --p01 SERIES to check all eight double-cache cells of one exact series.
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
from csi_lab.capacity import range_issue
from csi_lab.frames import Frame, index_events
from csi_lab.readout import CHECK, HEADER, Window
from csi_lab.store import digest, encode, one, rows
from modes import HEAD

LIMITS_MS = {
    ("usb", 100): (3500, 5000),
    ("ethernet", 100): (2500, 3500),
    ("usb", 1024): (28000, 35000),
    ("ethernet", 1024): (18000, 24000),
}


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
    start = idx // 16 * 16
    req = Window(gen, peer, count, 1228, start, 1 << (idx - start), idx + 1)
    packet = wire(
        HEADER.pack(
            b"CSB2", 3, peer, 0, 1, gen, idx + 1, start, idx, count, 1228, len(raw)
        )
        + raw
    )
    k, row = req.parse(packet)
    decoded = Frame.from_wire(k, row, frame.arrival_mono_us)
    if row != frame.wire() or decoded != frame:
        raise ValueError(f"lane {peer} index {idx} differs")
    return decoded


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
        if lanes.keys() != ref["counts"].keys():
            raise ValueError("lane set")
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


def p01_error(d, t, driver):
    """Check observed settings, not just the requested command line."""
    cfg = t.get("config", {})
    if (
        not d.get("software")
        or not d.get("hardware")
        or d.get("window") != 16
        or driver.get("window") != 16
        or driver.get("protocol") != "RANGE"
        or t.get("target_count") != d["count"]
        or cfg.get("channel") != 11
        or cfg.get("mode_id") != 4
        or cfg.get("phy") != "HE SU"
        or cfg.get("bandwidth_hz") != 20_000_000
        or cfg.get("period_us") != d["period"] * 1000
    ):
        return "missing build or unexpected P01 settings"
    devices = t.get("devices", {})
    physical = set()
    for role, path in (("tx", d["path"]), ("A", "cache"), ("B", "cache")):
        device = devices.get(role, {})
        info = device.get("info") or {}
        board = d.get("boards", {}).get(role, {})
        if (
            range_issue(info)
            or not info.get("build_id")
            or not info.get("physical_id")
            or device.get("path") != path
            or board.get("path") != path
            or board.get("build") != info["build_id"]
            or board.get("fw") != info["firmware"]
            or board.get("protocols") != info["protocols"]
        ):
            return f"{role}: missing or inconsistent RANGE evidence"
        physical.add(info["physical_id"])
    if len(physical) != 3:
        return "duplicate physical board"
    counts = d["verified"].get("counts", {})
    if set(counts) != {"A", "B"} or any(
        driver.get("lanes", {}).get(role, {}).get(key) != counts[role]
        for role in counts
        for key in ("total", "verified", "prefix")
    ):
        return "frozen lane counts differ"
    if (
        not isinstance((driver.get("bridge") or {}).get("timeouts"), int)
        or not isinstance(driver.get("retries"), int)
        or d["verified"].get("payload_bytes") != sum(counts.values()) * 490
    ):
        return "missing transfer counters or unexpected HE SU payload"


def report(path, check=True, *, p01=False, data=None):
    d = data if data is not None else json.loads(path.read_text(encoding="utf8"))
    v = d.get("verified") or {}
    t = d.get("trace") or {}
    a = next((x["transfer"] for x in t.get("agents", []) if x.get("transfer")), {})
    f = a.get("driver") or {}
    devices = t.get("devices", {})
    identities = {
        k: (board.get("info") or {}).get("physical_id") for k, board in devices.items()
    }
    builds = {}
    for role in sorted(devices.keys() | d.get("boards", {}).keys()):
        info = devices.get(role, {}).get("info") or {}
        board = d.get("boards", {}).get(role, {})
        builds[role] = {
            "fw": info.get("firmware", board.get("fw")),
            "build": info.get("build_id", board.get("build")),
            "protocols": info.get("protocols", board.get("protocols")),
        }
    rec = {
        "id": d["id"],
        "run": d["id"][:13],
        "series": d.get("series"),
        "software": d.get("software"),
        "boards": builds,
        "rig": digest(encode(identities)) if identities else None,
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
        "timeouts": (f.get("bridge") or {}).get("timeouts"),
        "reply_bytes": f.get("reply_bytes"),
        "upload_peak": a.get("upload_peak"),
        "cpu_ms": round(a.get("process_cpu_ns", 0) / 1e6),
        "frames": sum(v.get("counts", {}).values()),
        "matched": v.get("matched"),
        "selected": v.get("selected"),
        "payload": v.get("payload_bytes"),
        "steps": len(d.get("progress", [])),
    }
    if "error" in d and d["error"] is not None:
        rec["error"] = d["error"] or "attempt failed"
        return rec
    if (
        rec["selected"] != d["count"]
        or t.get("state") != "completed"
        or type(rec["drain_ms"]) not in (int, float)
        or not math.isfinite(rec["drain_ms"])
        or rec["drain_ms"] <= 0
    ):
        rec["error"] = "no verified result"
    elif d["count"] == 1024 and d["rx"] == "double" and rec["frames"] < 2400:
        rec["error"] = "workload below 2400"
    elif p01:
        rec["error"] = p01_error(d, t, f)
    if (check or p01) and not rec["error"]:
        try:
            rec["replayed"] = verify(path.parent, d)
        except (
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
            OSError,
            sqlite3.Error,
        ) as exc:
            rec["error"] = "replay: " + str(exc)
    if rec["error"]:
        # Corrupt, incomplete or incomparable evidence must never be waived
        # by a high run success rate.
        rec["invalid_evidence"] = True
    return rec


def cohort(r):
    return r["series"], r["software"], r["rig"], encode(r["boards"])


def statistics(samples):
    runs = [r for r in samples if not r["warmup"]]
    good = [r for r in runs if not r["error"]]
    times = sorted(r["drain_ms"] for r in good)

    def percentile(p):
        # Compare raw times to the limits, never rounded display values.
        return times[math.ceil(p * len(times)) - 1] if times else None

    return {
        "attempts": len(runs),
        "success": len(times),
        "success_rate": len(times) / len(runs) if runs else None,
        "successful_totals": {
            key: sum(r[key] for r in good)
            if good and all(r[key] is not None for r in good)
            else None
            for key in ("frames", "payload", "selected", "timeouts", "retries")
        },
        "warmups": len(samples) - len(runs),
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95) if len(times) >= 30 else None,
        "max_ms": percentile(1),
        "bad": [r["run"] for r in runs if r["error"]],
        "bad_warmups": [r["run"] for r in samples if r["warmup"] and r["error"]],
    }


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
        groups[key, cohort(r)].append(r)
    output = []
    for (combo, _), samples in groups.items():
        output.append(
            {
                "cell": combo,
                **{k: samples[0][k] for k in ("series", "software", "boards", "rig")},
                **statistics(samples),
            }
        )
    return output


def assess_p01(records):
    # Use the intended cell even for a failed discovery with no driver trace.
    cells = {
        (path, period, count): [] for path, count in LIMITS_MS for period in (10, 50)
    }
    issues = []
    seen = set()
    for r in sorted(records, key=lambda r: r["id"]):  # UUIDv7 is time ordered.
        key = (r["path"], r["period"], r["count"])
        if r["id"] in seen:
            issues.append(f"{r['run']}: duplicate attempt")
        elif key not in cells or (r["rx"], r["channel"], r["mode"]) != (
            "double",
            11,
            4,
        ):
            issues.append(f"{r['run']}: outside P01 matrix")
        else:
            cells[key].append(r)
        seen.add(r["id"])
    if len({cohort(r) for r in records if not r["error"]}) > 1:
        issues.append("mixed series, software, firmware or board identities")
    summary = []
    for key, samples in cells.items():
        path, _, count = key
        p50, p95 = LIMITS_MS[path, count]
        reasons = []
        if any(r.get("invalid_evidence") for r in samples):
            reasons.append("invalid evidence")
        if len({cohort(r) for r in samples if not r["error"]}) > 1:
            # Never compute a percentile over incompatible successful runs.
            reasons.append("mixed builds or boards")
            stats = {"attempts": sum(not r["warmup"] for r in samples)}
        else:
            stats = statistics(samples)
            if (
                stats["warmups"] != 3
                or stats["bad_warmups"]
                or not all(r["warmup"] for r in samples[:3])
            ):
                reasons.append("need three successful warmups before measurement")
            if stats["success"] < 30:
                reasons.append("fewer than 30 successful runs")
            if stats["attempts"] and stats["success_rate"] < 0.99:
                reasons.append("first-attempt success below 99%")
            if stats["p50_ms"] is not None and stats["p50_ms"] > p50:
                reasons.append("P50 above limit")
            if stats["p95_ms"] is not None and stats["p95_ms"] > p95:
                reasons.append("P95 above limit")
        summary.append(
            {
                "cell": key,
                **stats,
                "p50_limit_ms": p50,
                "p95_limit_ms": p95,
                "issues": reasons,
            }
        )
    return {
        "passed": not issues and not any(c["issues"] for c in summary),
        "issues": issues,
        "cells": summary,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--select", nargs="+")
    mode.add_argument(
        "--p01", metavar="SERIES", help="只读验收一个完整系列的双缓存八格"
    )
    args = parser.parse_args()
    formal = args.p01 is not None
    if formal and not args.p01.strip():
        parser.error("正式验收需要完整的系列名称")
    selectors = [args.p01] if formal else args.select
    found = set()
    records = []
    for path in sorted(Path("lab-backups/bench").glob("*/report.json")):
        d = json.loads(path.read_text(encoding="utf8"))
        selected = [
            v
            for v in selectors
            if d.get("series") == v or (not formal and d["id"].startswith(v))
        ]
        if not selected:
            continue
        if d.get("visit") or d.get("fault") or not d.get("capture"):
            parser.error("请选择未注入故障的单次录制报告")
        found.update(selected)
        records.append(report(path, p01=formal, data=d))
    if set(selectors) - found:
        parser.error("实验编号或分组不存在")
    result = {"samples": records}
    if formal:
        result["p01"] = assess_p01(records)
        failed = not result["p01"]["passed"]
    else:
        result["summary"] = summarize(records)
        failed = any(s["error"] for s in records)
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
