"""Read-only T10 report for dual-receiver iq_anchor runs, including failed reservations.

Pass one or more run directories or their parents. A trusted independent decoder
exchange belongs under each run's decoder/ directory. Recheck the original
samples, candidate list, full response and evidence. Never load cached audit
verdicts or follow a filename supplied by a decoder.
"""

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath

from csi_lab.hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    _schedule,
    receiver_models,
    rx_delay,
    window_us,
)
from csi_lab.signal.iq_events import LABELS, digest

from . import iq_events, iq_he
from .iq_anchor import diagnostic_flags, fingerprint
from .iq_first import observation as first_observation
from .iq_report import _application, _stats, _transition
from .iq_tx_latency import observations

INVALID = (
    OSError,
    KeyError,
    ValueError,
    TypeError,
    IndexError,
    AttributeError,
    OverflowError,
    RecursionError,
)
STAGES = (
    "sent",
    "all_anchors",
    "both_payloads",
    "tx_timing_verified",
    "trigger_verified",
    "same_event_verified",
    "relative_fit_supported",
    "restored",
)
FIT = (
    "relative_offset_samples",
    "drift_ppm",
    "validation_residual_samples",
    "common_samples",
    "common_fraction",
)
# A diagnostic can contain a filename, a radio payload or decoder-controlled
# text. Only publish a fixed vocabulary, even with --details.
REASONS = frozenset(
    [
        "REQUEST_CHANGED",
        "EVIDENCE_CHANGED",
        "DECODER_ROW_COUNT",
        "DECODER_ROW_BINDING",
        "UNDECLARED_FRAME",
        "MPDU_OR_INTERVAL",
        "DECODER_ROUND_BINDING",
        "DECODER_BOARD_BINDING",
        "MPDU_OR_FCS",
        "WRONG_IDENTITY",
        "UNEXPECTED_OR_REPEATED_FRAME",
        "DECODER_BINDING",
        "INVALID_OR_PARTIAL_INTERVAL",
        "CONSTANT_INTERVAL",
        "TARGET_UNCONFIRMED",
        "TARGET_TIME_MISMATCH",
        "MARKER_UNCONFIRMED",
        "MARKERS_NOT_DISTINCT",
        "MARKER_AMBIGUOUS_OR_WEAK",
        "DRIFT_OR_V_RESIDUAL",
        "DUPLICATE_RX_BYTES",
        "NO_INDEPENDENT_DECODE",
        "MISSING_OR_WRONG_DECODER_IDENTITY",
    ]
)


def _check(condition):
    if not condition:
        raise ValueError


def _profile(reservation):
    plan, before = reservation["plan"], reservation["before"]
    tx, rx = plan["tx"], plan["rx"]
    models = receiver_models(plan)
    boards = [tx, *rx]
    _check(len(rx) == 2 and len(set(boards)) == 3 and set(before) == set(boards))
    _check(all(re.fullmatch("[a-f0-9]{12}", b) for b in boards))
    pairs = plan.get("anchor_pairs", PAIRS)
    lead = plan.get("rx_lead_us", 0)
    slots = plan["schedule_us"]
    _check(
        len(slots) == 5
        and all(type(s) is int for s in slots)
        and tuple(slots) == _schedule([s for s in [slots[1], slots[3]] if s])
    )
    _check(
        plan["rate_hz"] == RATE
        and plan["center_hz"] == 2462000000
        and plan["delay_us"] == DELAY_US
    )
    tail = plan.get("trace_tail", [])
    _check(
        isinstance(tail, list)
        and (
            not tail
            or (
                len(tail) == 16
                and all(type(n) is int and n > 0 for n in tail)
                and sum(tail) + 125056 == pairs
            )
        )
    )
    roles = []
    for mac in boards:
        image = {
            "mac": mac,
            "csi_elf": before[mac]["running_elf"],
            "iq_elf": before[mac]["other_elf"],
        }
        _check(
            all(re.fullmatch("[a-f0-9]{64}", image[k]) for k in ("csi_elf", "iq_elf"))
            and _application(image, before[mac], "csi")
        )
        roles.append(
            {
                "board_id": fingerprint(mac)[:16],
                "csi_elf": image["csi_elf"],
                "iq_elf": image["iq_elf"],
            }
        )
    # Preserve receiver order, since reversing it reverses the fitted offset.
    return {
        **(
            {"tx_model": plan["tx_model"], "rx_models": list(models)}
            if "tx_model" in plan
            else {}
        ),
        "tx": roles[0],
        **diagnostic_flags(plan),
        **({"tx_origin": plan["tx_origin"]} if "tx_origin" in plan else {}),
        "rx": roles[1:],
        "anchor_pairs": pairs,
        "window_us": window_us(pairs),
        "rx_lead_us": lead,
        "rx_delay_us": rx_delay(lead),
        "schedule_us": slots,
        "rate_hz": RATE,
        "center_hz": plan["center_hz"],
        "delay_us": DELAY_US,
        "trace_tail": tail,
    }


def _recovered(report, profile):
    try:
        tx = report["plan"]["tx"]
        _check(
            report["restored"] is True and report["after"][tx] == report["before"][tx]
        )
        for mac, role in zip(report["plan"]["rx"], profile["rx"], strict=True):
            before = report["before"][mac]
            board = {"mac": mac, **role}
            iq = _transition(board, report["switch"][mac], before, "iq")
            csi = _transition(board, report["recovery"][mac], iq, "csi")
            _check(
                csi == report["after"][mac]
                and before["boot"] != csi["boot"]
                and csi["last_op"] != iq["last_op"]
            )
        return True
    except INVALID:
        return False


def _decode(folder, dual_ltf=False):
    exchange = folder / ("decoder-dual-ltf" if dual_ltf else "decoder")
    if not exchange.exists():
        raise ValueError("NO_INDEPENDENT_DECODE")
    _check(exchange.is_dir() and not exchange.is_symlink())
    previous = iq_he._read(exchange / "request.json")
    request, raw = iq_he._request(folder, "dual_ltf" if dual_ltf else None)
    # An archive may have moved to another computer. Compare the bound name,
    # never try the old path. All remaining request fields must match exactly.
    for old, new in zip(previous["receivers"], request["receivers"], strict=True):
        if PureWindowsPath(old["path"]).name != new["mac"] + ".iq8":
            raise ValueError("REQUEST_CHANGED")
        old["path"] = new["path"]
    if fingerprint(previous) != fingerprint(request):
        raise ValueError("REQUEST_CHANGED")
    response = iq_he._read(exchange / "response.json")
    evidence = iq_he._evidence(request, raw, response)
    if fingerprint(iq_he._read(exchange / "evidence.json")) != fingerprint(evidence):
        raise ValueError("EVIDENCE_CHANGED")
    return evidence


def _audit(folder, row, dual_ltf=False):
    try:
        evidence = _decode(folder, dual_ltf)
    except INVALID as exc:
        row["errors"].append(
            str(exc) if str(exc) in REASONS else "INVALID_DECODER_EXCHANGE"
        )
        evidence = None
    audit = iq_events.audit(folder, evidence)
    for stage in ("trigger_verified", "same_event_verified", "relative_fit_supported"):
        row[stage] = audit[stage]
    alignment = audit.get("alignment", {})
    if evidence is not None:
        for error in audit["errors"] + [alignment.get("error")]:
            if error:
                row["errors"].append(error if error in REASONS else "AUDIT_FAILED")
    # Preserve measured drift and the held-out residual even for rejected
    # fits. Only validated mappings have a usable common interval.
    if "fit" in alignment:
        fit = alignment["fit"]
        row["timing"].update(
            relative_offset_samples=fit["offset_samples"],
            drift_ppm=fit["drift_ppm"],
            validation_residual_samples=fit["validation_residual_samples"],
        )
    if row["relative_fit_supported"]:
        row["timing"].update(
            common_samples=alignment["common_samples"],
            common_fraction=alignment["common_samples"]
            / row["profile"]["anchor_pairs"],
        )


def _receiver(folder, report, row, index, mac):
    # An anchor may have been received even when the following DMA chain
    # failed, and valid raw bytes can survive a transmitter timeout.
    data = report["round"]
    try:
        role = {"mac": mac, **row["profile"]["rx"][index]}
        obs = _transition(role, report["switch"][mac], report["before"][mac], "iq")
        _check(obs["boot"] == data["members"][mac])
        item = data["receivers"][mac]
        ctrl, cb, proxy, delay = (
            item[k] for k in ("rx_ctrl_us", "callback_us", "proxy_us", "proxy_delay_us")
        )
        _check(
            item["anchor"] is True
            and all(type(v) is int for v in (ctrl, cb, proxy, delay))
            and 0 <= ctrl < 2**32
            and 0 <= cb < proxy < 2**63
            and proxy - cb == delay
        )
        row["anchor_hits"] += 1
    except INVALID:
        row["errors"].append("RX_ANCHOR_UNVERIFIED")
        return None
    target = row["profile"]["rx_delay_us"]
    if not target <= delay <= target + 100:
        row["errors"].append("RX_PROXY_TIMING")
        return None
    row["timing"][f"rx{index}_proxy_delay_us"] = delay
    try:
        payload = iq_events._read_rx(report, folder, mac, require_release=False)
        row["complete_payloads"] += 1
        if row["profile"].get("retained_bench") and item["board"] == "C5":
            try:
                iq_events._check_release(report, folder, mac, payload)
            except INVALID:
                row["errors"].append("RETENTION_NOT_CONFIRMED")
        return digest(payload)
    except INVALID:
        row["errors"].append("RX_PAYLOAD_UNVERIFIED")
        receipt = item.get("receipt")
        profile = row["profile"]
        if (
            profile.get("first_anomaly")
            and profile.get("rx_models", ["C5", "C5"])[index] == "C5"
        ):
            row.setdefault("first_anomalies", {})[f"rx{index}"] = first_observation(
                item, profile["trace_tail"], data["round_no"]
            )
        match = (
            re.match(r"IQ8CHAIN (\d+) step (\d{1,2}) ", receipt)
            if isinstance(receipt, str)
            else None
        )
        pairs = row["profile"]["anchor_pairs"]
        if (
            match
            and match[1] == str(pairs)
            and int(match[2]) < (25 if pairs == PAIRS else 16)
        ):
            row["failed_steps"].append(int(match[2]))
        return None


def _tx_limits(label):
    return (0, 4000) if label == "R" else (200, 500)


def _failed_receipts(r, profile, slots, queued, acked, reason):
    # Untrusted diagnostic strings are never quoted in the report. Rebuild the
    # entire queued prefix before publishing any numbers, including R's origin.
    lines = r["failed_times"]
    _check(isinstance(lines, list) and len(lines) == queued and not r.get("times"))
    events = {}
    origin = observed_acks = 0
    for i, line in enumerate(lines):
        label, offset = slots[i]
        slot = int(label[1]) if label.startswith("D") else 0
        target = origin + DELAY_US + offset if i else 0
        match = re.fullmatch(
            rf"@ITIME {r['round_no']} {i} {label[0]} {slot} {i} {target} "
            r"([0-9]{1,10}) (-1|[0-9]{1,10}) (-1|0|1)",
            line,
        )
        _check(match)
        submitted, callback, ok = map(int, match.groups())
        _check(target <= submitted < 2**31 and (i or not submitted))
        _check(callback == -1 or (ok != -1 and submitted <= callback < 2**31))
        observed_acks += ok == 1
        submit_limit, callback_limit = _tx_limits(label)
        submit_delta = submitted - target
        # -1 is an absent/overflowed timestamp, not a negative delay.
        callback_delta = callback - target if callback >= 0 else None
        if i < queued - 1 or reason in ("SEND", "LATE", "HOME"):
            _check(
                ok == 1
                and submit_delta <= submit_limit
                and callback >= 0
                and callback_delta <= callback_limit
            )
        elif reason == "NACK":
            _check(ok == 0)
        elif reason == "LATE_ACK":
            _check(ok == 1 and (callback < 0 or callback_delta > callback_limit))
        if not i and profile.get("tx_origin") == "reference_callback":
            origin = callback
        events[label] = {
            "scheduled_us": target,
            "submitted_delta_us": submit_delta,
            "submitted_limit_us": submit_limit,
            "submitted_over_limit": submit_delta > submit_limit,
            "callback_status": {-1: "unknown", 0: "rejected", 1: "accepted"}[ok],
            "callback_delta_us": callback_delta,
            "callback_limit_us": callback_limit,
            "callback_over_limit": callback_delta > callback_limit
            if callback >= 0
            else None,
        }
    _check(observed_acks == acked)
    return events


def _failed_tx(r, profile):
    """Attribute a failed ISTAT only to this round. Never certify a schedule."""
    status = r.get("tx_status")
    if not isinstance(status, str) or " failed " not in status:
        return None
    out = {
        "reason": "UNKNOWN",
        "stage": "UNKNOWN",
        "evidence": "rejected",
        "events": {},
    }
    slots = [
        ("R", 0),
        *[(k, t) for k, t in zip(LABELS, profile["schedule_us"], strict=True) if t],
    ]
    match = re.fullmatch(
        rf"@ISTAT {r['round_no']} failed ([0-6]) ([0-6]) {len(slots)} "
        r"(NACK|LATE_ACK|TIMEOUT|LATE|SEND|EXPIRED|HOME) home",
        status,
    )
    if not match:
        return out
    queued, acked = int(match[1]), int(match[2])
    reason = match[3]
    if not 0 <= acked <= queued <= len(slots) or queued - acked > 1:
        return out
    if reason == "NACK" and acked != queued - 1:
        return out
    if reason not in ("NACK", "TIMEOUT", "EXPIRED") and acked != queued:
        return out
    # NACKs and timeouts concern the last queued frame. A failed dispatch
    # concerns the next one and has no measured submit or callback time.
    if reason in ("NACK", "LATE_ACK", "TIMEOUT"):
        if not queued:
            return out
        out["stage"] = slots[queued - 1][0]
    elif reason in ("SEND", "LATE"):
        if queued == len(slots):
            return out
        out["stage"] = slots[queued][0]
    out["reason"] = reason
    if "failed_times" not in r or (queued and r["failed_times"] == []):
        out["evidence"] = "missing"
    else:
        try:
            out["events"] = _failed_receipts(r, profile, slots, queued, acked, reason)
            out["evidence"] = "bound"
        except INVALID:
            pass
    return out


def _round(folder, report, row, dual_ltf=False):
    r, plan = report["round"], report["plan"]
    tx = plan["tx"]
    boot = report["before"][tx]["boot"]
    _check(
        r["run_id"] == report["run_id"]
        and r["plan_hash"] == fingerprint(plan)
        and r["members"][tx] == boot
        and set(r["members"]) == set(report["before"])
        and set(r["receivers"]) == set(plan["rx"])
        and type(r["round_no"]) is int
        and 1 <= r["round_no"] < 2**31
    )
    if r.get("stop_unconfirmed"):
        row["errors"].append("STOP_UNCONFIRMED")
    if r["sent"] is not True:
        row["errors"].append("NOT_STARTED")
        return
    row["sent"] = True
    row["_round"] = fingerprint([tx, boot, r["round_no"]])
    try:
        iq_events._schedule_check(report)
    except INVALID:
        reason = "TX_INCOMPLETE"
        failure = row["tx_failure"] = _failed_tx(r, row["profile"])
        if failure and failure["reason"] != "UNKNOWN":
            reason = "TX_" + failure["reason"]
        row["errors"].append(reason)
    else:
        row["tx_timing_verified"] = True
        for item in r["times"]:
            label = (
                "D" + str(int(item["slot"])) if item["kind"] == "D" else item["kind"]
            )
            for field in ("submitted_us", "callback_us"):
                row["timing"][f"tx_{label}_{field}"] = (
                    item[field] - item["scheduled_us"]
                )
    if plan.get("tx_latency"):
        row["tx_latency"] = observations(
            r,
            plan["schedule_us"],
            verified=row["tx_timing_verified"],
            failure=row["tx_failure"],
        )
    hashes = [_receiver(folder, report, row, i, m) for i, m in enumerate(plan["rx"])]
    row["all_anchors"] = row["anchor_hits"] == 2
    if all(hashes):
        if hashes[0] == hashes[1]:
            row["errors"].append("DUPLICATE_RX_BYTES")
        else:
            row["both_payloads"] = True
    if report.get("storage_confirmed", True) is not True:
        row["errors"].append("PAYLOAD_NOT_CONFIRMED")
    elif (
        row["tx_timing_verified"]
        and row["both_payloads"]
        and "RETENTION_NOT_CONFIRMED" not in row["errors"]
    ):
        if r.get("trigger_verified") is True:
            _audit(folder, row, dual_ltf)
        else:
            row["errors"].append("TRIGGER_UNCONFIRMED")


def _row():
    return {
        **dict.fromkeys(STAGES, False),
        "anchor_hits": 0,
        "complete_payloads": 0,
        "timing": {},
        "tx_failure": None,
        "failed_steps": [],
        "errors": [],
        "profile": None,
    }


def inspect(folder, *, dual_ltf=False):
    folder = Path(folder)
    row = _row()
    reason = "INVALID_RESERVATION"
    try:
        initial = iq_he._read(folder / "reservation.json")
        # The first bench tree also contains a conventional single-board
        # iq_wired rehearsal. It has no anchor reservation or participants.
        plan = initial["plan"]
        if (
            isinstance(plan, dict)
            and {"mac", "model", "csi_elf", "iq_elf", "profile"} <= plan.keys()
            and not {"tx", "rx"}.intersection(plan)
            and "run_id" not in initial
        ):
            return None
        _check(re.fullmatch("[0-9a-f]{32}", initial["run_id"]))
        row["id"] = fingerprint(initial["run_id"])[:20]
        row["profile"] = _profile(initial)
        row["tx_boot_id"] = fingerprint(
            initial["before"][initial["plan"]["tx"]]["boot"]
        )[:20]
        reason = "MISSING_OR_INVALID_RESULT"
        report = iq_he._read(folder / "result.json")
        row["_record"] = fingerprint(report)
        reason = "RESERVATION_CHANGED"
        iq_events._check_reservation(initial, report)
        row["restored"] = _recovered(report, row["profile"])
        if not row["restored"]:
            row["errors"].append("RESTORE_UNVERIFIED")
        reason = "MISSING_OR_INVALID_ROUND"
        _round(folder, report, row, dual_ltf)
    except INVALID:
        row["errors"].append(reason)
    row["errors"] = sorted(set(row["errors"]))
    return row


def _folders(roots):
    found = set()
    for root in map(Path, roots):
        if root.is_symlink() or not root.is_dir():
            raise ValueError("INVALID_ROOT")
        for base, dirs, files in os.walk(root):
            dirs[:] = [
                d
                for d in dirs
                if d not in ("decoder", "decoder-dual-ltf")
                and not (Path(base) / d).is_symlink()
            ]
            if {"reservation.json", "result.json"}.intersection(files):
                found.add(Path(base).resolve())
    return sorted(found)


def _counts(rows):
    failures = [r["tx_failure"] for r in rows if r["tx_failure"]]
    return {
        "attempts": len(rows),
        **{
            k: sum(r[k] for r in rows)
            for k in (*STAGES, "anchor_hits", "complete_payloads")
        },
        "errors_by_attempt": dict(Counter(e for r in rows for e in r["errors"])),
        "tx_failures": {
            "n": len(failures),
            **{
                f"by_{key}": dict(Counter(f[key] for f in failures))
                for key in ("stage", "reason", "evidence")
            },
        },
        "rx_failed_steps": dict(
            Counter(str(s) for r in rows for s in r["failed_steps"])
        ),
    }


def _failure_timing(rows):
    # A separate denominator for each terminal stage. Do not fold the
    # successful prefix into the timing of complete, verified schedules.
    stages = defaultdict(list)
    for row in rows:
        if f := row["tx_failure"]:
            stages[f["stage"]].append(f["events"].get(f["stage"], {}))
    result = {}
    for label, events in stages.items():
        stage = result[label] = {
            "n": len(events),
            "callback_status": dict(
                Counter(e.get("callback_status", "unknown") for e in events)
            ),
        }
        limits = _tx_limits(label) if label != "UNKNOWN" else (None, None)
        for field, limit in zip(("submitted", "callback"), limits, strict=True):
            key = f"{field}_delta_us"
            values = [e[key] for e in events if e.get(key) is not None]
            stage[key] = {
                **_stats(values, len(events)),
                "limit_us": limit,
                "over_limit": sum(e.get(f"{field}_over_limit") is True for e in events),
            }
    return result


def _latency(rows, labels):
    # A failed burst has a shorter prefix. Count missing values separately.
    stages = {}
    for label in labels:
        entries = [
            r["tx_latency"]["events"][label]
            for r in rows
            if label in r.get("tx_latency", {}).get("events", {})
        ]
        stages[label] = {
            "observed": len(entries),
            "callback_before_return": sum(
                v["callback_before_return"] is True for v in entries
            ),
            **{
                k: _stats([v[k] for v in entries if v[k] is not None], len(rows))
                for k in (
                    "submit_to_api_us",
                    "api_duration_us",
                    "api_to_callback_us",
                    "after_return_us",
                )
            },
        }
    return {
        "coverage": dict(
            Counter(r.get("tx_latency", {}).get("status", "not_read") for r in rows)
        ),
        "stages": stages,
    }


def _group(rows):
    totals = _counts(rows)
    profile = rows[0]["profile"]
    sent, n = totals["sent"], len(rows)
    labels = [
        "R",
        *[k for k, t in zip(LABELS, profile["schedule_us"], strict=True) if t],
    ]
    names = [
        *FIT,
        "rx0_proxy_delay_us",
        "rx1_proxy_delay_us",
        *(
            f"tx_{label}_{field}_us"
            for label in labels
            for field in ("submitted", "callback")
        ),
    ]
    timing = {}
    for key in names:
        values = [r["timing"][key] for r in rows if key in r["timing"]]
        timing[key] = {**_stats(values, n), "min": min(values, default=None)}
    return {
        "profile": profile,
        **totals,
        "timing": timing,
        "tx_failure_timing": _failure_timing(rows),
        **({"tx_latency": _latency(rows, labels)} if profile.get("tx_latency") else {}),
        "distinct_tx_boot_ids": len({r["tx_boot_id"] for r in rows}),
        "anchor_fraction_per_sent_receiver": totals["anchor_hits"] / (2 * sent)
        if sent
        else None,
        "payload_fraction_per_sent_receiver": totals["complete_payloads"] / (2 * sent)
        if sent
        else None,
        "same_event_fraction_per_attempt": totals["same_event_verified"] / n,
        "same_event_fraction_per_sent": totals["same_event_verified"] / sent
        if sent
        else None,
        "relative_fit_fraction_per_attempt": totals["relative_fit_supported"] / n,
    }


def summarize(roots, *, details=False, dual_ltf=False):
    rows, by_id, by_round = [], {}, {}
    duplicates = excluded_wired = 0
    for folder in _folders(roots):
        row = inspect(folder, dual_ltf=dual_ltf)
        if row is None:
            excluded_wired += 1
            continue
        prior = by_id.get(row.get("id")) or by_round.get(row.get("_round"))
        if prior is None:
            rows.append(row)
            prior = row
        else:
            duplicates += 1
            if prior != row:
                profile = (
                    prior["profile"] if prior["profile"] == row["profile"] else None
                )
                prior.update(_row(), profile=profile, errors=["CONFLICTING_COPY"])
        if "id" in row:
            by_id[row["id"]] = prior
        if "_round" in row:
            by_round[row["_round"]] = prior
    groups = defaultdict(list)
    for row in rows:
        row.pop("_record", None)
        row.pop("_round", None)
        if row["profile"]:
            groups[fingerprint(row["profile"])].append(row)
    return {
        **_counts(rows),
        "duplicates": duplicates,
        "detector": "dual_ltf" if dual_ltf else "legacy",
        "excluded_wired": excluded_wired,
        "unassigned": sum(not r["profile"] for r in rows),
        "groups": [_group(groups[key]) for key in sorted(groups)],
        "scope": "T10 offline evidence only. No hardware sign-off. Cold starts and ADC start skew unknown.",
        "timing_basis": "TX relative to scheduled times, verified schedules only. RX callback-to-entry proxies on local clocks. "
        "Separate failed TX deltas are measured from each scheduled time on the TX clock. "
        "Only the terminal stage is pooled per failure. Unknown timestamps are missing, not zero. "
        "Fit estimates map rx0 samples to rx1 and include rejected fits. Common interval requires V and target checks. "
        "Signed median and nearest-rank p95. Missing per attempt.",
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        **({"details": rows} if details else {}),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--details", action="store_true")
    parser.add_argument(
        "--dual-ltf",
        action="store_true",
        help="Require the separate decoder-dual-ltf exchange",
    )
    args = parser.parse_args(argv)
    try:
        report = summarize(args.roots, details=args.details, dual_ltf=args.dual_ltf)
    except INVALID:
        parser.error("Invalid or unreadable batch directory")
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(
        not report["attempts"]
        or report["unassigned"] > 0
        or "CONFLICTING_COPY" in report["errors_by_attempt"]
    )


if __name__ == "__main__":
    raise SystemExit(main())
