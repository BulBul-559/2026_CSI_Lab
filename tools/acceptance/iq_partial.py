"""Offline, diagnostic-only IQB1 frame locations from explicitly failed rounds.

Use ROUND --prepare PRIVATE_NEW_DIRECTORY outside the original acquisition.
To compare detectors, use --detector dual_ltf during preparation in a new
private directory. Inspection rebuilds the detector specified in its request.
Run iq_lab_he_decode there, then use ROUND --inspect PRIVATE_DIRECTORY.
Only request.json is created here. Keep the private decoder response isolated.
There is no acceptance verdict, evidence file, synchronization proof or H5.
"""

import argparse
import json
import re
from pathlib import Path

from csi_lab.hardware.iq_anchor import receiver_models
from csi_lab.iq_schedule import BenchDocument
from csi_lab.signal.iq_events import (
    LABELS,
    SAMPLES_US,
    SEARCH_US,
    _frame,
    component_order,
    digest,
)

from . import iq_anchor_report as report
from . import iq_he
from .iq_anchor import fingerprint
from .iq_events import _read_rx, _require
from .iq_wired import _private

_SCOPE = "failed-round-diagnostic-only"


def _paths(directory, exchange):
    directory, exchange = Path(directory), Path(exchange)
    _require(
        directory.is_dir() and not directory.is_symlink() and not exchange.is_symlink(),
        "INVALID_DIRECTORY",
    )
    directory = directory.resolve(strict=True)
    exchange = exchange.resolve()
    _require(
        not exchange.is_relative_to(directory)
        and not directory.is_relative_to(exchange),
        "SEPARATE_EXCHANGE_REQUIRED",
    )
    return directory, exchange


def _request(directory, *, detector=None):
    _require(detector in (None, "dual_ltf"), "UNKNOWN_DETECTOR")
    result = iq_he._read(directory / "result.json")
    row = report.inspect(directory)
    _require(
        row
        and row.get("_record") == fingerprint(result)
        and row["restored"]
        and row["all_anchors"]
        and row["both_payloads"]
        and result.get("storage_confirmed") is True,
        "UNCONFIRMED_ROUND",
    )
    failure, r, plan = row["tx_failure"], result["round"], result["plan"]
    _require(
        failure
        and failure["evidence"] == "bound"
        and row["errors"] == ["TX_" + failure["reason"]]
        and r["trigger_verified"] is False
        and r["same_event_verified"] is False
        and r["aligned"] is False
        and r["times"] == []
        and re.fullmatch(r"[0-9a-f]{64}", r["token_sha256"]),
        "EXPLICIT_FAILURE_REQUIRED",
    )
    if "published" in plan:
        BenchDocument.model_validate(plan["published"]).match(plan)
    sent = failure["events"]
    _require(len(sent) > 1 and "R" in sent, "NO_MEASUREMENT_PREFIX")
    receivers, samples = [], {}
    for mac, model in zip(plan["rx"], receiver_models(plan), strict=True):
        raw = samples[mac] = _read_rx(result, directory, mac)
        receivers.append(
            {
                "mac": mac,
                "model": model,
                "boot_id": r["members"][mac],
                "path": str(directory / f"{mac}.iq8"),
                "sha256": digest(raw),
                "candidates": iq_he._candidates(raw)
                if detector is None
                else iq_he._candidates(raw, detector=detector),
            }
        )
    _require(len(set(samples.values())) == 2, "DUPLICATE_RX_BYTES")
    request = {
        "purpose": _SCOPE,
        **({"detector": detector} if detector else {}),
        "schema_version": 1,
        "tx": plan["tx"],
        "run_id": r["run_id"],
        "round_no": r["round_no"],
        "plan_hash": r["plan_hash"],
        "source_sha256": fingerprint(result),
        "receivers": receivers,
    }
    return request, samples, failure, result


def prepare(directory, exchange, *, detector=None):
    directory, exchange = _paths(directory, exchange)
    request, _, _, _ = _request(directory, detector=detector)
    exchange.mkdir(mode=0o700, exist_ok=False)
    _private(exchange / "request.json", request)
    return {
        "scope": _SCOPE,
        **({"detector": detector} if detector else {}),
        "prepared": True,
        "candidate_counts": [len(rx["candidates"]) for rx in request["receivers"]],
    }


def _locations(source, raw, frames, events, result):
    plan, r = result["plan"], result["round"]
    # Check the original IQB1 frame, including FCS and the round token. This
    # diagnostic deliberately reports out-of-window frames, never accepts them.
    order = component_order(frames)
    last_seq = last_end = 0
    hits = []
    for frame in frames:
        kind, slot, seq = _frame(
            bytes.fromhex(frame["mpdu_hex"]),
            plan["tx"],
            r["round_no"],
            r["token_sha256"],
        )
        label = f"D{slot}" if kind == "D" else kind
        _require(
            label in events
            and events[label][0] == seq
            and seq > last_seq
            and (kind == "D" or slot == 0),
            "FRAME_OUTSIDE_PREFIX",
        )
        first, end = frame["first"], frame["end"]
        _require(
            last_end <= first < end <= len(raw) // 2
            and 1024 <= end - first <= SAMPLES_US * 500
            and not frame["ambiguous"]
            and frame["confidence"] >= 0.8
            and raw[2 * first : 2 * end]
            != raw[2 * first : 2 * first + 2] * (end - first),
            "INVALID_INTERVAL",
        )
        last_seq, last_end = seq, end
        nominal = events[label][1]
        delta = first - nominal * SAMPLES_US
        hits.append(
            {
                "label": label,
                "first": first,
                "end": end,
                "nominal_us": nominal,
                "delta_us": delta / SAMPLES_US,
                "outside_slot": abs(delta) > SEARCH_US * SAMPLES_US,
                "quality": frame["confidence"],
            }
        )
    return {
        "model": source["model"],
        "order": order,
        "frames": hits,
        "missing": [
            label for label in events if not any(h["label"] == label for h in hits)
        ],
    }


def inspect(directory, exchange):
    directory, exchange = _paths(directory, exchange)
    _require(
        exchange.is_dir()
        and {p.name for p in exchange.iterdir()} == {"request.json", "response.json"},
        "ISOLATED_EXCHANGE_REQUIRED",
    )
    prior = iq_he._read(exchange / "request.json")
    detector = prior.get("detector")
    request, samples, failure, result = _request(directory, detector=detector)
    _require(
        fingerprint(prior) == fingerprint(request),
        "REQUEST_CHANGED",
    )
    # Bind every candidate, even non-frames. Never save or return decoded MPDUs.
    decoded = iq_he._evidence(request, samples, iq_he._read(exchange / "response.json"))
    nominal = dict(zip(LABELS, result["plan"]["schedule_us"], strict=True))
    events = {
        label: (seq, nominal[label])
        for seq, label in enumerate(failure["events"])
        if label != "R"
    }
    receivers = []
    for source in request["receivers"]:
        mac = source["mac"]
        frames = decoded["receivers"][mac]["frames"]
        receivers.append(_locations(source, samples[mac], frames, events, result))
    return {
        "scope": _SCOPE,
        **({"detector": detector} if detector else {}),
        "failure_stage": failure["stage"],
        "failure_reason": failure["reason"],
        "index_basis": "zero-based sample pairs on each receiver clock, end exclusive",
        "delta_basis": "preamble start minus nominal slot, no timing correction",
        "slot_tolerance_us": SEARCH_US,
        "receivers": receivers,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path)
    action.add_argument("--inspect", type=Path)
    parser.add_argument("--detector", choices=["dual_ltf"])
    args = parser.parse_args(argv)
    if args.detector and not args.prepare:
        parser.error("--detector requires --prepare")
    try:
        result = (
            prepare(args.directory, args.prepare, detector=args.detector)
            if args.prepare
            else inspect(args.directory, args.inspect)
        )
    except report.INVALID:
        parser.error("Failed-round data or private decoder exchange not valid")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
