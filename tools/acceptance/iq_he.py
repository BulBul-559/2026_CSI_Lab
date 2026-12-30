"""Private IQB1 decode handoff. Neither operation opens devices or a service.

--prepare creates request.json with every detected 20 MHz preamble cluster,
including out-of-slot starts. All offsets count zero-based sample pairs.
--verify requires all rows of a trusted independent MATLAB response, including
failed decodes. Only the audit may be displayed. Never publish the exchange.
"""

import argparse
import json
import re
from pathlib import Path

from csi_lab.signal.iq_events import digest
from csi_lab.signal.iq_he import _candidates, _evidence, _frames, _unique

from .iq_anchor import fingerprint
from .iq_events import (
    _check_reservation,
    _read_rx,
    _require,
    _schedule_check,
    _tx_origin,
    audit,
)
from .iq_wired import _private

__all__ = ["_candidates", "_evidence", "_frames", "main", "prepare", "verify"]


def _request(directory, detector=None):
    directory = Path(directory).resolve(strict=True)
    report = json.loads((directory / "result.json").read_bytes())
    initial = json.loads((directory / "reservation.json").read_bytes())
    _check_reservation(initial, report)
    _require(report.get("storage_confirmed", True) is True, "PAYLOAD_NOT_CONFIRMED")
    _schedule_check(report)
    r = report["round"]
    samples = {mac: _read_rx(report, directory, mac) for mac in report["plan"]["rx"]}
    _require(
        len(set(samples.values())) == 2 and r["trigger_verified"] is True,
        "INCOMPLETE_ROUND",
    )
    plan = report["plan"]
    request = {
        "schema_version": 1,
        "tx": report["plan"]["tx"],
        "run_id": r["run_id"],
        "round_no": r["round_no"],
        "plan_hash": r["plan_hash"],
        **_tx_origin(report),
        **({"detector": detector} if detector is not None else {}),
        "receivers": [
            {
                "mac": mac,
                **({"model": plan["rx_models"][i]} if "rx_models" in plan else {}),
                "boot_id": r["members"][mac],
                "path": str(directory / f"{mac}.iq8"),
                "sha256": digest(raw),
                "candidates": _candidates(raw, detector),
            }
            for i, (mac, raw) in enumerate(samples.items())
        ],
    }
    return request, samples


def prepare(directory, exchange, detector=None):
    request, _ = _request(directory, detector)
    exchange = Path(exchange)
    exchange.mkdir(mode=0o700, exist_ok=False)
    _private(exchange / "request.json", request)
    return {
        "prepared": True,
        "candidate_counts": [len(rx["candidates"]) for rx in request["receivers"]],
    }


def _read(path):
    _require(
        not path.is_symlink() and path.stat().st_size <= 8 * 1024 * 1024,
        "EXCHANGE_FILE",
    )
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def verify(directory, exchange):
    exchange = Path(exchange)
    _require(exchange.is_dir() and not exchange.is_symlink(), "INVALID_EXCHANGE")
    _require(
        not any((exchange / k).exists() for k in ("evidence.json", "audit.json")),
        "ALREADY_AUDITED",
    )
    previous = _read(exchange / "request.json")
    request, samples = _request(directory, previous.get("detector"))
    _require(fingerprint(previous) == fingerprint(request), "REQUEST_CHANGED")
    response = _read(exchange / "response.json")
    evidence = _evidence(request, samples, response)
    report = audit(directory, evidence)
    _private(exchange / "evidence.json", evidence)
    _private(exchange / "audit.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument("--prepare", type=Path)
    commands.add_argument("--verify", type=Path)
    parser.add_argument(
        "--detector",
        choices=("dual_ltf",),
        help="Add dual long-training candidates during preparation",
    )
    args = parser.parse_args(argv)
    if args.verify and args.detector:
        parser.error("Verification uses the detector recorded at preparation")
    try:
        if args.prepare:
            result = prepare(args.directory, args.prepare, args.detector)
        else:
            result = verify(args.directory, args.verify)
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        OSError,
        RecursionError,
    ) as exc:
        # Keep private decoder strings and packet contents out of diagnostics.
        reason = (
            str(exc)
            if re.fullmatch("[A-Z0-9_]{1,64}", str(exc))
            else "INVALID_EXCHANGE"
        )
        parser.error(reason)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if args.prepare or result["same_event_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
