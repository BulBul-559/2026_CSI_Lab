"""Offline iq_anchor + verified iq_he exchange → unreviewed iq-h5/1 research package.

Use ROUND_DIRECTORY EXCHANGE [--write NEW.h5 | --verify EXISTING.h5].
The default round trip uses memory. Requires trusted private independent decoder
receipts. This checks them again, without running MATLAB or opening devices.
"""

import argparse
import io
import json
import re
from pathlib import Path

from csi_lab.hardware.iq_anchor import PAIRS, RATE, receiver_models
from csi_lab.iq_schedule import BenchDocument
from csi_lab.signal.iq import snapshot_quality
from csi_lab.signal.iq_events import component_order
from csi_lab.signal.iq_h5 import read_package, write_package

from .iq_anchor import diagnostic_flags, fingerprint
from .iq_events import _require, _tx_origin, audit
from .iq_he import _evidence, _read, _request
from .iq_tx_latency import observations
from .iq_wired import _private


def _source(directory, exchange):
    _require(exchange.is_dir() and not exchange.is_symlink(), "INVALID_EXCHANGE")
    result = _read(directory / "result.json")
    initial = _read(directory / "reservation.json")
    _require(
        all(
            fingerprint(initial[k]) == fingerprint(result[k])
            for k in ("plan", "run_id", "before")
        ),
        "RESERVATION_CHANGED",
    )
    previous = _read(exchange / "request.json")
    request, samples = _request(directory, previous.get("detector"))
    _require(
        fingerprint(previous) == fingerprint(request),
        "REQUEST_CHANGED",
    )
    response = _read(exchange / "response.json")
    evidence = _evidence(request, samples, response)
    _require(
        fingerprint(_read(exchange / "evidence.json")) == fingerprint(evidence),
        "EVIDENCE_CHANGED",
    )
    proof = audit(directory, evidence)
    _require(
        fingerprint(_read(exchange / "audit.json")) == fingerprint(proof),
        "AUDIT_CHANGED",
    )
    _require(
        proof["same_event_verified"] is True
        and proof["trigger_verified"] is True
        and not proof["errors"]
        and proof["evidence_source"] == "independent_decode"
        and proof["decode_sha256"] == fingerprint(evidence),
        "SAME_EVENT_NOT_VERIFIED",
    )
    _require(
        fingerprint(result) == fingerprint(_read(directory / "result.json")),
        "RESULT_CHANGED",
    )
    # Only use rows which survived FCS, slot, identity and interval validation.
    # A decoded order is not an RF calibration or a spectral polarity check.
    orders = {}
    for receiver in response["receivers"]:
        order = component_order(
            [row for row in receiver["rows"] if row["stage"] == "frame"]
        )
        mac = receiver["mac"]
        _require(
            order and order == proof["receivers"][mac].get("order", order),
            "INCONSISTENT_COMPONENT_ORDER",
        )
        orders[mac] = order
    return result, proof, samples, orders


def _plan(source):
    # Reconstruct the complete public plan, rejecting unknown extensions rather
    # than copying arbitrary strings or private fields from a trial directory.
    plan = {
        key: source[key]
        for key in ("tx", "rx", "rate_hz", "center_hz", "delay_us", "schedule_us")
    }
    _require(
        isinstance(plan["rx"], list)
        and isinstance(plan["schedule_us"], list)
        and all(type(plan[k]) is int for k in ("rate_hz", "center_hz", "delay_us")),
        "INVALID_PLAN_PARAMETER",
    )
    for key in ("anchor_pairs", "rx_lead_us"):
        if key in source:
            _require(type(source[key]) is int, "INVALID_PLAN_PARAMETER")
            plan[key] = source[key]
    models = receiver_models(source)
    if "tx_model" in source:
        plan.update(tx_model=source["tx_model"], rx_models=list(models))
        if "tx_origin" in source:
            plan["tx_origin"] = "reference_callback"
    plan.update(diagnostic_flags(source))
    if "trace_tail" in source:
        tail = source["trace_tail"]
        _require(
            isinstance(tail, list) and all(type(x) is int for x in tail), "INVALID_TAIL"
        )
        plan["trace_tail"] = tail
    if "published" in source:
        doc = BenchDocument.model_validate(source["published"])
        doc.match(plan)
        plan["published"] = doc.model_dump()
    return plan


def _events(trial, proof):
    # All transmitter timestamps are relative to R on the Tx clock. They are
    # neither measured antenna emission times nor Rx sample indices.
    events = []
    for event in trial["times"]:
        kind = event["kind"]
        label = f"D{event['slot']}" if kind == "D" else kind
        received = {}
        for mac, rx in proof["receivers"].items():
            frame = rx["decoded"].get(label)
            if frame:
                received[mac] = {
                    key: frame[key]
                    for key in ("first", "end", "confidence", "slice_sha256")
                }
        events.append(
            {
                "event_id": label,
                "role": {"R": "reference", "D": "target"}.get(kind, "marker"),
                "slot_id": int(event["slot"]),
                "seq": int(event["seq"]),
                "scheduled_us": int(event["scheduled_us"]),
                "submitted_us": event["submitted_us"],
                "callback_us": event["callback_us"],
                "callback_deadline_us": int(event["scheduled_us"])
                + (4000 if kind == "R" else 500),
                "status": "sent",
                "received": received,
            }
        )
    return events


def _identity(device, boot):
    elf = device["running_elf"]
    _require(re.fullmatch("[0-9a-f]{64}", elf), "INVALID_FIRMWARE_DIGEST")
    return {"physical_id": device["mac"], "boot_id": boot, "elf_sha256": elf}


def _segment(result, mac, order, raw):
    plan, trial = result["plan"], result["round"]
    rx = trial["receivers"][mac]
    n = len(raw) // 2
    clock = {
        k: rx[k] for k in ("rx_ctrl_us", "callback_us", "proxy_us", "proxy_delay_us")
    }
    _require(all(type(t) is int for t in clock.values()), "INVALID_RX_TIMES")
    return {
        "item_id": mac,
        "round_id": str(trial["round_no"]),
        "segment_id": "1",
        "role": "rx",
        "model": rx["board"],
        **_identity(result["switch"][mac]["observed"], trial["members"][mac]),
        "ue": None,
        "position_m": None,
        "orientation": None,
        "node": None,
        "connection": "uart",
        "antenna": None,
        "expected_samples": plan.get("anchor_pairs", PAIRS),
        "sample_count": n,
        "valid_range": [0, n],
        "first_sample": 0,
        "gaps": [],
        "center_hz": int(plan["center_hz"]),
        "actual_center_hz": None,
        "rate_hz": RATE,
        "actual_rate_hz": None,
        "bandwidth_hz": None,
        "gain": None,
        "gain_changes": None,
        "encoding": "int8-interleaved",
        "order": order,
        "order_source": "HE20_decode_hypothesis",
        "order_verified": False,
        "spectral_direction": None,
        "timebase": "local_sample_index_nominal_rate",
        "sample_interval_us": [0, n * 1_000_000 / RATE],
        "absolute_start_us": None,
        "trigger": {**clock, "proxy_calibrated": False, "timebase": "receiver_local"},
        "sha256": rx["sha256"],
        "crc32": rx["crc32"],
        "crc32_scope": "whole_segment",
        "integrity_verified": True,
    }


def _package(directory, exchange):
    result, proof, samples, orders = _source(directory, exchange)
    trial = result["round"]
    plan = _plan(result["plan"])
    tx = plan["tx"]
    rid = str(trial["round_no"])
    _require(re.fullmatch("[0-9a-f]{32}", result["run_id"]), "INVALID_RUN_ID")
    _require(fingerprint(plan) == trial["plan_hash"], "PLAN_NOT_REPRODUCIBLE")
    parts = [
        (raw, _segment(result, mac, orders[mac], raw))
        for mac, raw in sorted(samples.items())
    ]
    quality = {
        mac: snapshot_quality(raw, RATE, orders[mac]) for mac, raw in samples.items()
    }
    # Alignment and thresholds come only from the fresh audit. Do not copy any
    # frame payloads, command responses, decoder names or private exchange files.
    manifest = {
        "package_id": result["run_id"],
        "run_id": result["run_id"],
        "source": "iq-anchor-dual-bench",
        "purpose": "research",
        "state": "unreviewed",
        "reviews": [],
        "recapture_of": None,
        "operator": None,
        "coordinate_system": None,
        "unknown_fields": "null means not recorded or not calibrated on this bench",
        "plan_version": 1,
        "plan": plan,
        "plan_hash": trial["plan_hash"],
        "expected_rounds": 1,
        "round_no": trial["round_no"],
        "authorization": "one_shot_bench_tx_completed",
        "restored": proof["restored"],
        "transmitter": {
            **_identity(result["before"][tx], trial["members"][tx]),
            **({"model": plan["tx_model"]} if "tx_model" in plan else {}),
            "bs": None,
            "format": "HE20",
            "bandwidth_hz": 20_000_000,
            "timebase": "tx_local_relative_to_R_submission"
            if "tx_origin" in plan
            else "tx_local_relative_to_R",
            **_tx_origin(result),
            "rf_time_uncertainty_us": None,
        },
        "reference": {"method": "IQB1", "physical_id": tx, "seq": 0},
        "events": {rid: _events(trial, proof)},
        "index_convention": "sample pairs, zero-based, end exclusive",
        "sync_requirement": plan.get("published", {})
        .get("station", {})
        .get("required", "same_event"),
        "trigger_verified": True,
        "same_event_verified": True,
        "relative_fit_supported": proof["relative_fit_supported"],
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "alignment": proof["alignment"],
        "alignment_model": "peer_index = scale * reference_index + offset_samples",
        "verification": {
            "algorithm": "iq_he/1 + iq_events/1",
            "evidence_source": proof["evidence_source"],
            "decode_sha256": proof["decode_sha256"],
            "audit_sha256": fingerprint(proof),
            "thresholds": proof["thresholds"],
        },
        "quality": {rid: quality},
    }
    if manifest["sync_requirement"] == "aligned":
        _require(proof["relative_fit_supported"] is True, "RELATIVE_FIT_NOT_VERIFIED")
    if plan.get("tx_latency"):
        manifest["transmitter"]["latency"] = observations(
            trial, plan["schedule_us"], verified=True
        )
    return manifest, parts


def _verify(path, manifest, parts):
    contents, recovered = read_package(path)
    _require(
        fingerprint(contents) == fingerprint(manifest)
        and len(parts) == len(recovered)
        and all(
            a == b and fingerprint(m) == fingerprint(n)
            for (a, m), (b, n) in zip(parts, recovered, strict=True)
        ),
        "H5_MISMATCH",
    )


def archive(directory, exchange, *, write=None, verify=None):
    """Reproduce the complete package, validating every original IQ8 byte."""
    _require(write is None or verify is None, "WRITE_OR_VERIFY")
    manifest, parts = _package(Path(directory), Path(exchange))
    if verify is None:
        data = io.BytesIO()
        write_package(data, manifest, parts)
        _verify(data, manifest, parts)
        if write is not None:
            _private(Path(write), data.getvalue())
            verify = write
    if verify is not None:
        _verify(Path(verify), manifest, parts)
    return {
        "purpose": manifest["purpose"],
        "readback_verified": True,
        "samples_per_receiver": [len(raw) // 2 for raw, _ in parts],
        "same_event_verified": True,
        "relative_fit_supported": manifest["relative_fit_supported"],
        "common_samples": manifest["alignment"].get("common_samples"),
        "sample_sync_verified": False,
        "absolute_time_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("exchange", type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--write", type=Path)
    options.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        result = archive(**vars(args))
    except (
        ValueError,
        KeyError,
        OSError,
        IndexError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        # Never echo private paths or decoder payloads in CLI errors.
        parser.error(
            str(exc) if re.fullmatch("[A-Z_]{1,64}", str(exc)) else "INVALID_PAIR_OR_H5"
        )
    print(json.dumps(result, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
