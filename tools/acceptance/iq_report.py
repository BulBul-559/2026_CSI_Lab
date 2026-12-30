"""Offline counts for T02/T05/T07. Read iq_wired dual attempt directories only.

python -m tools.acceptance.iq_report output/rounds [more_roots] [--details]

Optional timing.json per attempt (or result.json fields) may provide positive
elapsed_s, switch_s, restore_s, export_s and an operator-recorded cold_start_id.
Elapsed time includes the full command. Never infer timing from file dates or
substitute the capture duration for switch latency. The report cannot certify
physical test conditions, clock or frequency. Same-target checks require
separate transactions on both applications.
"""

import argparse
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from csi_lab.hardware.iq_wired import select_profile
from csi_lab.signal.iq_receipt import verify_capture

HOST_TIMES = ("elapsed_s", "switch_s", "restore_s", "export_s")
WIRE_TIMES = ("host_request_to_header_ms", "host_drain_ms")
BOARD = ("model", "mac", "csi_elf", "iq_elf", "sync_bench")
GROUP = (*BOARD, "profile", "center_hz", "order")
ARTIFACTS = {
    "reservation.json",
    "before-recovery.json",
    "result.json",
    "capture.iq8",
    "timing.json",
}
INVALID = (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError)


def _read_json(path, record, *, optional=False):
    if not path.exists() and optional:
        return {}
    try:
        if path.is_symlink() or path.stat().st_size > 1024 * 1024:
            raise ValueError
        raw = path.read_bytes()
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise TypeError
        record["artifacts"][path.name] = hashlib.sha256(raw).hexdigest()
        return obj
    except INVALID:
        record["warnings" if optional else "errors"].append(
            f"{'invalid' if path.exists() else 'missing'}:{path.name}"
        )
        return {}


def _number(x):
    return type(x) in (float, int) and 0 < x < 1e9 and math.isfinite(x)


def _timings(rec, result, external):
    values = {}
    capture = result.get("capture")
    capture = capture if isinstance(capture, dict) else {}
    for key in (*HOST_TIMES, *WIRE_TIMES):
        entries = [
            v[key]
            for v in ((external, result) if key in HOST_TIMES else (capture,))
            if key in v and v[key] is not None
        ]
        if not entries:
            continue
        if all(_number(v) and v == entries[0] for v in entries):
            values[key] = entries[0]
        else:
            rec["warnings"].append("invalid_or_conflicting:" + key)
    rec["times"] = values
    ident = external.get("cold_start_id", result.get("cold_start_id"))
    rec["cold_start_id"] = (
        str(ident) if type(ident) in (int, str) and str(ident).strip() else None
    )


def _application(plan, info, app):
    other = "iq" if app == "csi" else "csi"
    return (
        info["mac"] == plan["mac"]
        and info["running"] == app
        and info["idle"] is True
        and info["state"] == "valid"
        and re.fullmatch("[a-f0-9]{16}", info["boot"])
        and info["running_elf"] == plan[app + "_elf"]
        and info["other_elf"] == plan[other + "_elf"]
    )


def _transition(plan, step, previous, app):
    observed = step["observed"]
    if not (
        step["status"] == "confirmed"
        and step["original"] == previous
        and step["target"]["mac"] == plan["mac"]
        and step["target"]["target"] == app
        and step["target"]["boot"] == previous["boot"]
        and all(step["target"][k] == plan[k] for k in ("csi_elf", "iq_elf"))
        and _application(plan, observed, app)
        and re.fullmatch("[a-f0-9]{16}", step["op"])
        and step["op"] == observed["last_op"]
        and previous["boot"] != observed["boot"]
    ):
        raise ValueError
    return observed


def _roundtrip(plan, prior, record, rec):
    before = prior["before"]
    try:
        if not (_application(plan, before, "csi") and before == record["before"]):
            raise ValueError
        iq = _transition(plan, record["switch"], before, "iq")
        rec["entered_iq"] = True
        rec["operation"] = record["switch"]["op"]
        rec["boots"] = [before["boot"], iq["boot"]]
        after = _transition(plan, record["recovery"], iq, "csi")
        if not (
            record["after"] == after
            and record["restored"] is True
            and after["boot"] != before["boot"]
            and after["last_op"] != iq["last_op"]
        ):
            raise ValueError
        rec["boots"].append(after["boot"])
        rec["restored"] = True
        if "repeat_iq" in record or "repeat_csi" in record:
            rec["repetition"] = False
            for expected in (iq, after):
                step = record["repeat_" + expected["running"]]
                if not (
                    step["status"] == "unchanged"
                    and step["target"]["target"] == expected["running"]
                    and step["original"] == step["observed"] == expected
                    and step["target"]["boot"] == expected["boot"]
                    and all(
                        step["target"][k] == plan[k]
                        for k in ("mac", "csi_elf", "iq_elf")
                    )
                    and step["commit_ack"] is False
                    and step["confirmation_ack"] is False
                    and not step["error"]
                    and not step["cleanup_error"]
                ):
                    raise ValueError
            rec["repetition"] = True
    except INVALID:
        rec["errors"].append(
            "restore_unverified" if rec["entered_iq"] else "switch_unverified"
        )


def _payload(folder, plan, record, checkpoint, rec):
    """Re-read one raw object at a time. Check board receipt and pre-restore hash."""
    try:
        p = select_profile(plan["profile"], plan["center_hz"])
        capture = record["capture"]
        path = folder / "capture.iq8"
        if not (
            rec["entered_iq"]
            and not plan.get("sync_bench")
            and p.board == plan["model"]
            and p.pairs == plan["sample_count"]
            and p.rate_hz == plan["rate_hz"]
            and p.baud != 115200
            and plan["order"] in ("IQ", "QI")
            and record["file"] == path.name
            and record["file_verified"] is True
            and capture["profile"] == p.name
            and capture["center_hz"] == p.center_hz
            and capture["mac"] == plan["mac"]
            and capture["boot"] == rec["boots"][1]
            and capture["iq_elf"] == plan["iq_elf"]
            and capture["trigger_requested"] is True
            and capture["verified"] is True
            and capture["released"] is True
            and capture["stage"] == "complete"
            and not rec["partials"]
            and not path.is_symlink()
            and path.stat().st_size == p.pairs * 2 == capture["bytes_received"]
        ):
            raise ValueError
        raw = path.read_bytes()
        proof = verify_capture(raw, capture["receipt"], p.pairs, p.rate_hz)
        if proof["board"] != p.board or any(
            capture.get(k) != v for k, v in proof.items()
        ):
            raise ValueError
        rec["artifacts"][path.name] = proof["sha256"]
        rec["raw_verified"] = True
        rec["post_restore_match"] = rec["restored"] and (
            checkpoint.get("capture") == capture
            and checkpoint.get("file_verified") is True
        )
    except INVALID:
        rec["errors"].append("capture_unverified")


def inspect(folder):
    """Return one row even for an interrupted attempt. Exclude other experiments."""
    rec = {
        "path": str(folder),
        "group": {},
        "artifacts": {},
        "errors": [],
        "warnings": [],
        "partials": {},
        "entered_iq": False,
        "restored": False,
        "raw_verified": None,
        "post_restore_match": None,
        "success": False,
        "conflict": False,
    }
    prior = _read_json(folder / "reservation.json", rec)
    result = _read_json(folder / "result.json", rec)
    checkpoint = _read_json(folder / "before-recovery.json", rec, optional=True)
    timing = _read_json(folder / "timing.json", rec, optional=True)
    latest = result or checkpoint or prior
    plan = prior.get("plan") or latest.get("plan") or {}
    if isinstance(plan, dict) and ("tx" in plan or plan.get("stream_bench") is True):
        return None
    _timings(rec, latest, timing)
    rec["incomplete"] = not result or type(result.get("success")) is not bool
    for path in folder.glob("*.partial"):
        rec["partials"][path.name] = (
            path.stat().st_size if path.is_file() and not path.is_symlink() else None
        )
    if rec["partials"]:
        rec["errors"].append("partial_payload")
    if rec["incomplete"]:
        rec["errors"].append("incomplete")
    elif result.get("success") is not True or result.get("error"):
        rec["errors"].append("attempt_failed")
    if result.get("error"):
        rec["failure"] = str(result["error"])[:240]
    try:
        if not (
            plan["model"] in ("S31", "C5")
            and re.fullmatch("[a-f0-9]{12}", plan["mac"])
            and all(
                re.fullmatch("[a-f0-9]{64}", plan[k]) for k in ("csi_elf", "iq_elf")
            )
            and plan["csi_elf"] != plan["iq_elf"]
            and type(plan.get("sync_bench", False)) is bool
            and (
                plan["profile"] is None
                and plan.get("center_hz") is None
                and plan.get("order") is None
                or (
                    isinstance(plan["profile"], str)
                    and type(plan["center_hz"]) is int
                    and plan["order"] in ("IQ", "QI")
                )
            )
        ):
            raise ValueError
        rec["group"] = {k: plan.get(k) for k in GROUP}
        rec["group"]["sync_bench"] = plan.get("sync_bench", False)
        if latest.get("plan") != plan:
            raise ValueError
        _roundtrip(plan, prior, latest, rec)
        if plan["profile"] is not None:
            rec["raw_verified"] = False
            _payload(folder, plan, latest, checkpoint, rec)
        elif "capture" in latest or (folder / "capture.iq8").exists():
            rec["errors"].append("unexpected_capture")
        if rec["restored"] and (
            any(
                checkpoint.get(k) != latest.get(k)
                for k in ("plan", "before", "switch", "capture", "repeat_iq")
            )
            or rec["post_restore_match"] is False
        ):
            rec["errors"].append("missing_or_changed_checkpoint")
    except INVALID:
        rec["errors"].append("invalid_or_missing_binding")
    rec["success"] = not rec["errors"] and rec["restored"]
    rec["conflict"] = result.get("success") is True and not rec["success"]
    return rec


def _stats(values, total):
    data = sorted(values)
    return {
        "n": len(data),
        "missing": total - len(data),
        "median": median(data) if data else None,
        "p95": data[math.ceil(0.95 * len(data)) - 1] if data else None,
        "max": data[-1] if data else None,
    }


def _counts(rows):
    return {
        "attempts": len(rows),
        "success": sum(r["success"] for r in rows),
        "incomplete": sum(r["incomplete"] for r in rows),
        "partial": sum(bool(r["partials"]) for r in rows),
        "reported_success_conflicts": sum(r["conflict"] for r in rows),
        "entered_iq": sum(r["entered_iq"] for r in rows),
        "restored": sum(r["restored"] for r in rows),
        "errors": dict(Counter(e for r in rows for e in r["errors"])),
        "failures": dict(Counter(r["failure"] for r in rows if "failure" in r)),
        "warnings": dict(Counter(e for r in rows for e in r["warnings"])),
    }


def _group(rows):
    result = {**rows[0]["group"], **_counts(rows)}
    result["timing"] = {
        k: _stats((r["times"][k] for r in rows if k in r["times"]), len(rows))
        for k in (*HOST_TIMES, *WIRE_TIMES)
    }
    if result["profile"] is not None:
        good = sum(r["raw_verified"] is True and not r["incomplete"] for r in rows)
        result["T02"] = {
            "cold_start_ids": len(
                {r["cold_start_id"] for r in rows if r["cold_start_id"]}
            ),
            "post_restore_match": sum(r["post_restore_match"] is True for r in rows),
            "required_rounds": 30,
            "required_cold_starts": 3,
        }
        result["T07"] = {
            "verified_payloads": good,
            "required_rounds": 100,
            "minimum_verified_per_100": 99,
            "verified_fraction": good / len(rows),
        }
    return result


def _folders(roots):
    seen = set()
    for root in roots:
        if not Path(root).is_dir():
            raise ValueError(f"不是台架目录 {root}")
        for base, _, files in os.walk(root):
            if not ARTIFACTS.intersection(files) and not any(
                s.endswith(".partial") for s in files
            ):
                continue
            folder = Path(base).resolve()
            if folder not in seen:
                seen.add(folder)
                yield folder


def summarize(roots, *, details=False):
    rows = []
    duplicates = []
    seen = {}
    groups = defaultdict(list)
    boards = defaultdict(list)
    for folder in sorted(_folders(roots)):
        record = inspect(folder)
        if record is None:
            continue
        key = record["group"]
        if record.get("operation"):
            op = (key["mac"], record["operation"])
            if op in seen:
                duplicates.append(str(folder))
                first = seen[op]
                if any(
                    first[k] != record[k]
                    for k in ("artifacts", "partials", "success", "incomplete")
                ):
                    first["errors"].append("conflicting_copy")
                    first.update(
                        conflict=True,
                        success=False,
                        restored=False,
                        post_restore_match=False,
                        raw_verified=False,
                    )
                continue
            seen[op] = record
        rows.append(record)
        if key:
            groups[tuple(key[k] for k in GROUP)].append(record)
            boards[tuple(key[k] for k in BOARD)].append(record)
    cycles = []
    for keys, attempts in boards.items():
        # Only elapsed times without a capture describe a pure round trip.
        pure = [r for r in attempts if r["group"]["profile"] is None and r["success"]]
        cycles.append(
            {
                **dict(zip(BOARD, keys, strict=True)),
                **_counts(attempts),
                "required_rounds": 20,
                "successful_switch_only_elapsed_s": _stats(
                    (
                        r["times"]["elapsed_s"]
                        for r in pure
                        if "elapsed_s" in r["times"]
                    ),
                    len(pure),
                ),
                "same_target_repetition_verified": (
                    len(pure)
                    == len([r for r in attempts if r["group"]["profile"] is None])
                    and all(r.get("repetition") for r in pure)
                    if any("repetition" in r for r in attempts)
                    else None
                ),
                "verified_repeat_trips": sum(r.get("repetition") is True for r in pure),
            }
        )
    return {
        **_counts(rows),
        "duplicate_operations": duplicates,
        "unassigned": sum(not r["group"] for r in rows),
        "T05_wired": cycles,
        "groups": [_group(g) for g in groups.values()],
        "percentiles": "median, P95 nearest rank; no imputation",
        "scope": "wired evidence only; no hardware sign-off",
        **({"details": rows} if details else {}),
    }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    report = summarize(args.roots, details=args.details)
    print(json.dumps(report, indent=2, allow_nan=False))
    if not report["attempts"] or report["reported_success_conflicts"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
