"""Read-only comparison of bench_range archives. Never opens a board port.
Use --select with a series name or one or more unique experiment prefixes.
Use --p01 SERIES to check all eight double-cache cells of one exact series.
Use --controls BASELINE CANDIDATE to compare matching single, mixed and USB cells.
"""

import argparse
import json
import math
import sqlite3
import sys
import zlib
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from csi_lab import archive, objects, tracing
from csi_lab.capacity import RANGE_PROTOCOL, range_issue
from csi_lab.frames import Frame, index_events
from csi_lab.hardware.protocol import HEAD
from csi_lab.http import Problem
from csi_lab.readout import CHECK, HEADER, Window
from csi_lab.store import digest, encode, one, rows

LIMITS_MS = {
    ("usb", 100): (3500, 5000),
    ("ethernet", 100): (2500, 3500),
    ("usb", 1024): (28000, 35000),
    ("ethernet", 1024): (18000, 24000),
}
CONTROLS = {
    "single": {"A": "cache"},
    "mixed": {"A": "cache", "B": "usb"},
    "wired": {"A": "usb", "B": "usb"},
}

RECEIVERS = {**CONTROLS, "double": {"A": "cache", "B": "cache"}}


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


def verify_formal_archive(cx, d, package, manifest, blocks):
    """Bind reported timing, host, assignments and receipts to this sealed run."""
    t = d["trace"]
    if tracing.report(cx, t["run_id"]) != t:
        raise ValueError("reported trace differs from archived trace")
    node = one(
        cx,
        "SELECT name,capabilities FROM node WHERE node_id=?",
        t["agents"][0]["node_id"],
    )
    caps = json.loads(node["capabilities"])
    if (
        node["name"] != "PC-A"
        or caps["driver"] != d["software"]
        or caps["readout_protocol"] != RANGE_PROTOCOL
    ):
        raise ValueError("unexpected Agent or software")
    session = one(
        cx, "SELECT state,fault FROM session WHERE session_id=?", t["session_id"]
    )
    if (
        session != {"state": "closed", "fault": None}
        or package["run_id"] != t["run_id"]
        or package["status"] == "incomplete"
        or not package["ended_at"]
        or manifest["errors"]
        or manifest["package_id"] != t["package_id"]
        or manifest["run"]["run_id"] != t["run_id"]
        or manifest["run"]["frame_epoch"] != t["frame_epoch"]
        or manifest["session"]["session_id"] != t["session_id"]
        or json.loads(manifest["session"]["config"]) != t["config"]
        or {r["role"]: json.loads(r["mapping"]) for r in manifest["devices"]}
        != t["devices"]
    ):
        raise ValueError("unsealed or inconsistent session and manifest")
    expected = set(RECEIVERS[d["rx"]])
    if sorted(item["role"] for item in manifest["items"]) != sorted(expected):
        raise ValueError("manifest lane set")
    fields = ("sha256", "source_index", "chunk_no", "record_count", "size_bytes")
    if manifest["chunks"] != {
        role: [{k: chunk[k] for k in fields} for chunk in chunks]
        for role, chunks in blocks.items()
    }:
        raise ValueError("raw blocks differ from sealed manifest")
    for item in manifest["items"]:
        role = item["role"]
        row = one(cx, "SELECT summary FROM item_end WHERE item_id=?", item["item_id"])
        end = json.loads(row["summary"])
        count = d["verified"]["counts"][role]
        if (
            item["package_id"] != package["package_id"]
            or item["record_count"] != count
            or item["chunk_count"] != len(blocks[role])
            or end["chunk_count"] != item["chunk_count"]
            or row["summary"] != item["summary"]
            or end["end_reason"] != "complete"
            or end["record_count"] != count
            or end["cache_count"]
            != (count if RECEIVERS[d["rx"]][role] == "cache" else None)
            or end["crc_errors"] != 0
        ):
            raise ValueError(f"{role}: invalid final receipt")


def verify(root, d, *, formal=False):
    t = d["trace"]
    ref = d["verified"]
    store = SimpleNamespace(root=root.resolve())
    path = store.root / "lab.sqlite"
    # An immutable connection never creates -shm or -wal alongside an archive.
    # Refuse uncheckpointed snapshots rather than silently losing newer rows.
    wal = path.with_name("lab.sqlite-wal")
    pending = wal.exists() and wal.stat().st_size
    if formal and pending:
        raise ValueError("archive WAL is not empty")
    mode = "?mode=ro" if pending else "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path.as_uri() + mode, uri=True)) as cx:
        cx.row_factory = sqlite3.Row
        lanes, blocks = {}, {}
        for item in rows(
            cx, "SELECT * FROM item WHERE package_id=? ORDER BY role", t["package_id"]
        ):
            r = item["role"]
            blocks[r] = archive.chunks(cx, item["item_id"])
            data = archive.read_lane(store, blocks[r])
            if len(data) != ref["counts"][r] or item["record_count"] != len(data):
                raise ValueError("record count")
            # USB data has already passed read_lane's digest and CSB1 checks.
            # Only cache records have a RANGE index and the 1228-slot bound.
            if t.get("devices", {}).get(r, {}).get("path") == "usb":
                lanes[r] = data
            else:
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
        if formal:
            verify_formal_archive(cx, d, package, assets["manifest"], blocks)
            if (
                sum(len(f.qi) for lane in lanes.values() for f in lane)
                != ref["payload_bytes"]
            ):
                raise ValueError("archived payload size differs")
        actual = index_events(
            lanes,
            target=d["count"],
            **{k: t["config"][k] for k in ("channel", "secondary", "fmt", "length")},
        )
        if formal and any(
            lane["valid_count"]
            != lane["record_count"] - len(actual["excluded"][lane["role"]])
            for lane in t["lanes"]
        ):
            raise ValueError("archived valid count differs")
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
    receivers = RECEIVERS[d["rx"]]
    cached = {role for role, link in receivers.items() if link == "cache"}
    paths = {"tx": d["path"], **receivers}
    cfg = t.get("config", {})
    if (
        not d.get("software")
        or not d.get("hardware")
        or d.get("window") != 16
        or driver.get("window") != (16 if cached else None)
        or driver.get("protocol") != ("RANGE" if cached else "wired")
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
    if devices.keys() != paths.keys() or d.get("boards", {}).keys() != paths.keys():
        return "unexpected board set"
    for role, path in paths.items():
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
    if len(physical) != len(paths):
        return "duplicate physical board"
    counts = d["verified"].get("counts", {})
    if counts.keys() != receivers.keys() or any(
        type(n) is not int or n < d["count"] for n in counts.values()
    ):
        return "unexpected lane set or insufficient records"
    if set(driver.get("lanes", {})) != cached or any(
        driver.get("lanes", {}).get(role, {}).get(key) != counts[role]
        for role in cached
        for key in ("total", "verified", "prefix")
    ):
        return "frozen lane counts differ"
    timeouts = (driver.get("bridge") or {}).get("timeouts") if cached else 0
    if (
        type(timeouts) is not int
        or timeouts < 0
        or type(driver.get("retries")) is not int
        or driver["retries"] < 0
        or d["verified"].get("payload_bytes") != sum(counts.values()) * 490
    ):
        return "missing transfer counters or unexpected HE SU payload"
    return formal_trace_error(d, t, driver, sum(counts[k] for k in cached))


def formal_trace_error(d, t, driver, cached_frames):
    cfg = t["config"]
    devices = t["devices"]
    counts = d["verified"]["counts"]
    if (
        cfg.get("tx_path") != d["path"]
        or cfg.get("tx_device_id") != devices["tx"]["device_id"]
        or cfg.get("fmt") != 4
        or cfg.get("length") != 490
        or cfg.get("secondary") != 0
        or cfg.get("ltf") != "auto"
        or len(cfg["rx"]) != len(counts)
        or {x["role"]: (x["device_id"], x["path"]) for x in cfg["rx"]}
        != {
            r: (devices[r]["device_id"], path) for r, path in RECEIVERS[d["rx"]].items()
        }
    ):
        return "configuration differs"
    stamps = [
        t.get(k + "_ns") for k in ("recording", "draining", "finalizing", "committed")
    ]
    if (
        any(type(n) is not int or n <= 0 for n in stamps)
        or stamps != sorted(stamps)
        or (stamps[3] - stamps[1]) / 1e6 != t["drain_ms"]
        or t.get("failure") is not None
        or t.get("queue") is not None
        or len(t["agents"]) != 1
    ):
        return "inconsistent Hub timing, outcome or Agent count"
    agent = t["agents"][0]
    if (
        agent.get("type") != "drain"
        or agent.get("error")
        or agent["transfer"]["trace_id"] != t["trace_id"]
        or not agent.get("node_id")
        or any(
            dev["node_id"] != agent["node_id"]
            or dev["firmware_id"] != {"tx": 2, "A": 0, "B": 1}[role]
            or dev["info"]["slots"] != d["boards"][role]["slots"]
            for role, dev in devices.items()
        )
    ):
        return "unexpected Agent, role or capacity"
    if (
        driver.get("frames") != cached_frames
        or driver.get("expected") != cached_frames
        or (
            not cached_frames
            and (
                driver.get("requests") != 0 or driver["retries"] or driver.get("bridge")
            )
        )
        or d["verified"].get("matched") != t.get("matched")
        or not d["count"] <= t["matched"] <= min(counts.values())
        or len(t["lanes"]) != len(counts)
        or {lane["role"]: lane["record_count"] for lane in t["lanes"]} != counts
        or any(lane.get("missing_reason") for lane in t["lanes"])
    ):
        return "inconsistent transfer, lane or match counts"


def check_formal_request(d, *, controls):
    if (
        d.get("hardware") is not True
        or d.get("capture") is not True
        or d.get("visit") is not False
        or d.get("fault") is not None
        or d.get("remote_rx") is not None
        or d.get("slow_remote_ack", False) is not False
        or {"suppressed", "locations", "delayed_acks"} & d.keys()
        or d.get("rx") not in (CONTROLS if controls else {"double"})
        or d.get("path") not in ("usb", "ethernet")
        or (d["rx"] == "wired" and d["path"] != "usb")
        or d.get("period") not in (10, 50)
        or d.get("count") not in (100, 1024)
        or (d.get("channel"), d.get("mode"), d.get("window")) != (11, 4, 16)
        or type(d.get("warmup")) is not bool
        or not all(
            isinstance(d.get(k), str) and d[k].strip()
            for k in ("id", "series", "software")
        )
    ):
        raise ValueError("expected a local, fault-free P01 recording")


def report(path, check=True, *, p01=False, controls=False, data=None):
    d = data if data is not None else json.loads(path.read_text(encoding="utf8"))
    formal = p01 or controls
    if formal:
        check_formal_request(d, controls=controls)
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
        if controls:
            builds[role]["physical"] = digest(identities.get(role) or "")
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
    if formal:
        rec.update({key: t.get(key) for key in ("run_id", "trace_id", "package_id")})
        rec["manifest_sha256"] = v.get("manifest_sha256")
    if "error" in d and d["error"] is not None:
        rec["error"] = d["error"] or "attempt failed"
        if formal and (v or t.get("state") == "completed"):
            rec["invalid_evidence"] = True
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
    elif formal:
        rec["error"] = p01_error(d, t, f)
    if (check or formal) and not rec["error"]:
        try:
            if formal:
                rec["replayed"] = verify(path.parent, d, formal=True)
                if rec["replayed"] != rec["frames"]:
                    raise ValueError("replayed frame count")
            else:
                rec["replayed"] = verify(path.parent, d)
        except (
            KeyError,
            Problem,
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


def measured_cell(samples):
    """The same warmup, build isolation and first-attempt rules for both gates."""
    reasons = []
    if any(r.get("invalid_evidence") for r in samples):
        reasons.append("invalid evidence")
    if len({cohort(r) for r in samples if not r["error"]}) > 1:
        reasons.append("mixed builds or boards")
        return {"attempts": sum(not r["warmup"] for r in samples)}, reasons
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
    return stats, reasons


def evidence_issues(records):
    seen = defaultdict(set)
    issues = []
    for r in records:
        for field in ("id", "run_id", "trace_id", "package_id", "manifest_sha256"):
            value = r.get(field)
            if not value:
                if not r["error"]:
                    issues.append(f"{r['run']}: missing {field}")
            elif value in seen[field]:
                issues.append(f"{r['run']}: duplicate {field}")
            else:
                seen[field].add(value)
        if not r["error"] and (not r.get("replayed") or r["replayed"] != r["frames"]):
            issues.append(f"{r['run']}: no complete replay")
    return issues


def assess_p01(records):
    # Use the intended cell even for a failed discovery with no driver trace.
    cells = {
        (path, period, count): [] for path, count in LIMITS_MS for period in (10, 50)
    }
    issues = evidence_issues(records)
    for r in sorted(records, key=lambda r: r["id"]):  # UUIDv7 is time ordered.
        key = (r["path"], r["period"], r["count"])
        if key not in cells or (r["rx"], r["channel"], r["mode"]) != (
            "double",
            11,
            4,
        ):
            issues.append(f"{r['run']}: outside P01 matrix")
        else:
            cells[key].append(r)
    if len({cohort(r) for r in records if not r["error"]}) > 1:
        issues.append("mixed series, software, firmware or board identities")
    summary = []
    for key, samples in cells.items():
        path, _, count = key
        p50, p95 = LIMITS_MS[path, count]
        stats, reasons = measured_cell(samples)
        if stats.get("p50_ms") is not None and stats["p50_ms"] > p50:
            reasons.append("P50 above limit")
        if stats.get("p95_ms") is not None and stats["p95_ms"] > p95:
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


def assess_controls(records, baseline, candidate):
    if baseline == candidate:
        raise ValueError("control series must be distinct")
    groups = {name: defaultdict(list) for name in (baseline, candidate)}
    software = defaultdict(set)
    boards = defaultdict(set)
    issues = evidence_issues(records)
    for r in sorted(records, key=lambda r: r["id"]):
        name = r["series"]
        key = r["rx"], r["path"], r["period"], r["count"]
        groups[name][key].append(r)
        software[name].add(r["software"])
        if not r["error"]:
            for role, info in r["boards"].items():
                boards[role].add(encode(info))
    for name, cells in groups.items():
        if len(software[name]) > 1:
            issues.append(f"{name}: mixed software")
        for rx in sorted(CONTROLS.keys() - {k[0] for k in cells}):
            issues.append(f"{name}: missing {rx}")
    if any(len(versions) > 1 for versions in boards.values()):
        issues.append("different physical boards or firmware builds")
    left, right = groups[baseline], groups[candidate]
    summary = []
    for key in sorted(left.keys() | right.keys()):
        entry = {"cell": key, "issues": []}
        for side, cells in (("baseline", left), ("candidate", right)):
            stats, reasons = measured_cell(cells.get(key, []))
            entry[side] = stats
            entry["issues"].extend(f"{side}: {reason}" for reason in reasons)
        if not entry["issues"] and not issues:
            before = Decimal(str(entry["baseline"]["p95_ms"]))
            after = Decimal(str(entry["candidate"]["p95_ms"]))
            limit = before * Decimal("1.10")
            entry["p95_limit_ms"] = float(limit)
            entry["change_pct"] = float((after - before) * 100 / before)
            if after > limit:
                entry["issues"].append("P95 regression above 10%")
        summary.append(entry)
    return {
        "baseline": baseline,
        "candidate": candidate,
        "passed": not issues and not any(c["issues"] for c in summary),
        "issues": issues,
        "cells": summary,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "lab-backups" / "bench",
        help="实验报告根目录，默认读取项目下的 lab-backups/bench",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--select", nargs="+")
    mode.add_argument(
        "--p01", metavar="SERIES", help="只读验收一个完整系列的双缓存八格"
    )
    mode.add_argument(
        "--controls",
        nargs=2,
        metavar=("BASELINE", "CANDIDATE"),
        help="逐格比较单缓存、混合接收、全 USB 的两个完整系列",
    )
    args = parser.parse_args()
    formal = args.select is None
    selectors = args.controls or args.select or [args.p01]
    if formal and (
        any(not v.strip() for v in selectors) or len(set(selectors)) != len(selectors)
    ):
        parser.error("正式验收需要互不相同的完整系列名")
    found = set()
    records = []
    for path in sorted(args.reports_dir.glob("*/report.json")):
        try:
            d = json.loads(path.read_text(encoding="utf8"))
            if not isinstance(d, dict) or not isinstance(d.get("id"), str):
                raise TypeError("missing experiment ID")
        except (OSError, TypeError, ValueError) as exc:
            parser.error(f"{path}: {exc}")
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
        try:
            if formal and d["id"] != path.parent.name:
                raise ValueError("experiment ID differs from directory")
            records.append(
                report(
                    path,
                    p01=args.p01 is not None,
                    controls=args.controls is not None,
                    data=d,
                )
            )
        except (
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
            OverflowError,
        ) as exc:
            parser.error(f"{path}: {exc}")
    if set(selectors) - found:
        parser.error("实验编号或分组不存在")
    result = {"samples": records}
    if args.controls:
        result["controls"] = assess_controls(records, *args.controls)
        failed = not result["controls"]["passed"]
    elif args.p01:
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
