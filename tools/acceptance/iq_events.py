"""Read-only audit of a dual-receiver iq_anchor directory. No radios or Hub access.

Run python -m tools.acceptance.iq_events DIRECTORY [--evidence decode.json].
Without an external decoder only trigger records and energy are assessed.
Supply --evidence only from an independent, trusted per-recording decoder.
It must report the entire window's IQB1 frames in order, not selected peaks.
Never publish this file. It contains the original radio payloads.

External JSON schema (sample offsets are zero-based, end exclusive):
  schema_version=1, decoder=<name/version>, run_id, plan_hash, round_no,
  receivers={<mac>:{boot_id, sha256, frames:[{mpdu_hex, first, end,
  complete, ambiguous, confidence, slice_sha256, order}]}}
Only plans based on the R callback include tx_origin="reference_callback"
and tx_origin_us=<R callback relative to R submission> in the envelope.
order is IQ or QI, consistent within a receiver. Explicit hardware profiles
require an order per lane. Historical common-order C5 exchanges omit it.
mpdu_hex includes the MAC header and FCS. Hashes cover the raw IQ8 file
and the exact frame slice before any filtering or sample rearrangement.
"""

import argparse
import json
import re
from pathlib import Path

from csi_lab.hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    _schedule,
    check_window,
    receiver_models,
    rx_delay,
    window_us,
)
from csi_lab.iq_schedule import BenchDocument
from csi_lab.signal.iq_events import (
    ENERGY_DB,
    LABELS,
    SEARCH_US,
    component_order,
    decoded_events,
    digest,
    energy_windows,
    relative_fit,
)
from csi_lab.signal.iq_receipt import verify_capture

from .iq_anchor import fingerprint
from .iq_retained import release_record


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _check_reservation(initial, report):
    _require(
        all(initial[k] == report[k] for k in ("plan", "run_id", "before")),
        "RESERVATION_CHANGED",
    )
    if "guard_epoch_sha256" in initial or "guard_epoch_sha256" in report:
        epoch = initial.get("guard_epoch_sha256")
        _require(
            isinstance(epoch, str)
            and re.fullmatch("[0-9a-f]{64}", epoch)
            and epoch == report.get("guard_epoch_sha256"),
            "RESERVATION_CHANGED",
        )


def _tx_origin(report):
    # Legacy evidence is byte-for-byte stable. R submission remains timestamp 0
    # for both profiles, even when the later deadlines start at its callback.
    if "tx_origin" not in report["plan"]:
        return {}
    return {
        "tx_origin": report["plan"]["tx_origin"],
        "tx_origin_us": report["round"]["times"][0]["callback_us"],
    }


def _schedule_check(report):
    plan, r = report["plan"], report["round"]
    receiver_models(plan)
    if "published" in plan:
        BenchDocument.model_validate(plan["published"]).match(plan)
    window_us(plan.get("anchor_pairs", PAIRS))
    tx, rx = plan["tx"], plan["rx"]
    _require(
        len(rx) == 2
        and len({tx, *rx}) == 3
        and all(re.fullmatch(r"[0-9a-f]{12}", mac) for mac in [tx, *rx])
        and plan["rate_hz"] == RATE
        and plan["center_hz"] == 2462000000
        and plan["delay_us"] == DELAY_US,
        "INVALID_DUAL_PLAN",
    )
    requested = plan["schedule_us"]
    _require(
        len(requested) == 5
        and all(type(t) is int for t in requested)
        and tuple(requested)
        == _schedule([t for t in (requested[1], requested[3]) if t]),
        "INVALID_SLOTS",
    )
    n = r["round_no"]
    count = 1 + sum(bool(t) for t in requested)
    _require(
        type(n) is int
        and 1 <= n <= 2147483647
        and report["run_id"] == r["run_id"]
        and r["run_id"]
        and fingerprint(plan) == r["plan_hash"]
        and set(r["members"]) == {tx, *rx}
        and all(re.fullmatch("[0-9a-f]{16}", boot) for boot in r["members"].values())
        and all(
            report["before"][mac]["mac"] == mac
            and report["before"][mac]["running"] == "csi"
            and report["before"][mac]["state"] == "valid"
            and report["before"][mac]["idle"] is True
            for mac in [tx, *rx]
        )
        and r["members"][tx] == report["before"][tx]["boot"]
        and set(r["receivers"]) == set(rx)
        and r["sent"] is True
        and not r.get("error")
        and not r.get("stop_unconfirmed")
        and r["tx_status"] == f"@ISTAT {n} done {count} {count} {count} - home"
        and len(r["times"]) == count,
        "ROUND_OR_TX_INCOMPLETE",
    )
    events = {}
    slots = [
        ("R", 0),
        *[(key, t) for key, t in zip(LABELS, requested, strict=True) if t],
    ]
    origin = 0
    for i, ((label, t), actual) in enumerate(zip(slots, r["times"], strict=True)):
        slot = int(label[1]) if label.startswith("D") else 0
        when = origin + DELAY_US + t if i else 0
        submitted, callback = actual["submitted_us"], actual["callback_us"]
        _require(
            actual["kind"] == label[0]
            and actual["slot"] == slot
            and actual["seq"] == i
            and type(actual["scheduled_us"]) is int
            and actual["scheduled_us"] == when
            and type(submitted) is int
            and type(callback) is int
            and when <= submitted <= when + (200 if i else 0)
            and submitted <= callback <= when + (500 if i else 4000),
            "INVALID_TX_TIMING",
        )
        if i:
            # The Rx waveform still uses nominal offsets, with no clock correction.
            events[label] = {"offset_us": t, "slot": slot, "seq": i, "kind": label[0]}
        elif plan.get("tx_origin") == "reference_callback":
            origin = callback
    return events


def _check_release(report, directory, mac, raw):
    """Release is a storage fact, independent of RF or trigger quality."""
    r = report["round"]
    held = directory / "before-release.json"
    _require(
        report.get("storage_confirmed") is True
        and not report.get("recovery_deferred")
        and not held.is_symlink()
        and held.is_file()
        and held.stat().st_size <= 1_000_000,
        "RETENTION_NOT_CONFIRMED",
    )
    before = json.loads(held.read_bytes())
    proof = release_record(
        r["members"][mac], r["round_no"], raw, r["receivers"][mac], released=True
    )
    _require(
        before["recovery_deferred"] is True
        and before["storage_confirmed"] is True
        and all(
            fingerprint(before[k]) == fingerprint(report[k])
            for k in ("plan", "run_id", "before", "switch", "round")
        )
        and fingerprint(before["retention"][mac])
        == fingerprint({**proof, "released": False})
        and fingerprint(report["retention"][mac]) == fingerprint(proof),
        "RETENTION_NOT_CONFIRMED",
    )


def _read_rx(report, directory, mac, *, require_release=True):
    r = report["round"]
    item = r["receivers"][mac]
    delay = rx_delay(report["plan"].get("rx_lead_us", 0))
    switch = report["switch"][mac]
    obs = switch["observed"]
    _require(
        switch["status"] == "confirmed"
        and switch["original"] == report["before"][mac]
        and obs["last_op"] == switch["op"]
        and obs["other_elf"] == report["before"][mac]["running_elf"]
        and obs["running"] == "iq"
        and obs["mac"] == mac
        and obs["state"] == "valid"
        and obs["boot"] == r["members"][mac]
        and obs["boot"] != report["before"][mac]["boot"]
        and obs["running_elf"] == report["before"][mac]["other_elf"]
        and item["verified"] is True
        and "storage_error" not in item
        and item["anchor"] is True
        and not item.get("error")
        and 0 <= item["rx_ctrl_us"] < 2**32
        and 0 <= item["callback_us"] < item["proxy_us"] < 2**63
        and delay <= item["proxy_delay_us"] <= delay + 100
        and item["proxy_delay_us"] == item["proxy_us"] - item["callback_us"],
        "RX_TRIGGER_OR_BOOT",
    )
    path = directory / f"{mac}.iq8"
    pairs = report["plan"].get("anchor_pairs", PAIRS)
    _require(
        item["file"] == path.name
        and not path.is_symlink()
        and path.stat().st_size == item["bytes"] == pairs * 2,
        "RX_FILE",
    )
    raw = path.read_bytes()
    model = receiver_models(report["plan"])[report["plan"]["rx"].index(mac)]
    check_window(item["receipt"], pairs, model)
    proof = verify_capture(raw, item["receipt"], pairs, RATE)
    _require(
        proof["board"] == model
        and all(item.get(k) == v for k, v in proof.items())
        and item["payload_sha256"] == proof["sha256"],
        "RX_INTEGRITY",
    )
    if require_release and model == "C5" and report["plan"].get("retained_bench"):
        _check_release(report, directory, mac, raw)
    return raw


def _check_frames(report, evidence, samples, events, output):
    r = report["round"]
    _require(
        evidence["schema_version"] == 1
        and isinstance(evidence["decoder"], str)
        and evidence["decoder"].strip()
        and all(r[k] == evidence[k] for k in ("run_id", "plan_hash", "round_no"))
        and {k: evidence[k] for k in ("tx_origin", "tx_origin_us") if k in evidence}
        == _tx_origin(report)
        and type(evidence.get("tx_origin_us", 0)) is int
        and set(evidence["receivers"]) == set(samples)
        and re.fullmatch("[0-9a-f]{64}", r.get("token_sha256", "")),
        "MISSING_OR_WRONG_DECODER_IDENTITY",
    )
    decoded, orders = {}, {}
    explicit_order = "rx_models" in report["plan"]
    output["evidence_source"] = "independent_decode"
    output["decode_sha256"] = fingerprint(evidence)
    for mac, raw in samples.items():
        source = evidence["receivers"][mac]
        _require(
            source["boot_id"] == r["members"][mac] and source["sha256"] == digest(raw),
            "DECODER_BINDING",
        )
        frames = decoded_events(
            raw,
            source["frames"],
            events,
            report["plan"]["tx"],
            r["round_no"],
            r["token_sha256"],
        )
        order = component_order(source["frames"], required=explicit_order)
        if order:
            orders[mac] = order
            output["receivers"][mac]["order"] = order
        decoded[mac] = frames
        output["receivers"][mac]["decoded"] = frames
    first, second = decoded.values()
    targets = [label for label in events if label.startswith("D")]
    for k in targets:
        _require(
            k in first
            and k in second
            and first[k]["mpdu_sha256"] == second[k]["mpdu_sha256"]
            and first[k]["slice_sha256"] != second[k]["slice_sha256"]
            and abs(
                (first[k]["end"] - first[k]["first"])
                - (second[k]["end"] - second[k]["first"])
            )
            <= 2,
            "TARGET_UNCONFIRMED",
        )
    fit = relative_fit(samples, decoded, targets, orders=orders or None)
    output["alignment"] = fit
    if fit.get("error") == "TARGET_TIME_MISMATCH":
        raise ValueError(fit["error"])
    output.update(
        same_event_verified=True, relative_fit_supported=fit["relative_fit_supported"]
    )


def audit(directory, evidence=None):
    """Report partial failures. Never overwrite or upgrade acquisition metadata."""
    directory = Path(directory)
    out = {
        "evidence_source": "trigger_and_energy_only",
        "trigger_verified": False,
        "same_event_verified": False,
        "relative_fit_supported": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "restored": False,
        "receivers": {},
        "errors": [],
        "thresholds": {
            "energy_candidate_db": ENERGY_DB,
            "search_us": SEARCH_US,
            "correlation": 0.8,
            "max_drift_ppm": 100,
            "max_v_residual_samples": 1,
        },
    }
    invalid = (KeyError, TypeError, ValueError, OSError, AttributeError, IndexError)
    try:
        report = json.loads((directory / "result.json").read_bytes())
        initial = json.loads((directory / "reservation.json").read_bytes())
        _check_reservation(initial, report)
        events = _schedule_check(report)
        out.update(
            run_id=report["run_id"],
            round_no=report["round"]["round_no"],
            restored=report.get("restored") is True,
            **_tx_origin(report),
        )
        samples = {}
        for mac in report["plan"]["rx"]:
            try:
                raw = _read_rx(report, directory, mac)
                out["receivers"][mac] = {
                    "verified": True,
                    "energy": energy_windows(raw, events),
                }
                samples[mac] = raw
            except invalid as exc:
                out["receivers"][mac] = {"verified": False, "error": str(exc)[:160]}
        _require(report.get("storage_confirmed", True) is True, "PAYLOAD_NOT_CONFIRMED")
        _require(
            len(samples) == 2 and report["round"]["trigger_verified"] is True,
            "INCOMPLETE_ROUND",
        )
        _require(len(set(map(digest, samples.values()))) == 2, "DUPLICATE_RX_BYTES")
        out["trigger_verified"] = True
        _require(evidence is not None, "NO_INDEPENDENT_DECODE")
        _check_frames(report, evidence, samples, events, out)
    except invalid as exc:
        out["errors"].append(str(exc)[:160] or type(exc).__name__)
    return out


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("directory", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    decoded = json.loads(args.evidence.read_bytes()) if args.evidence else None
    report = audit(args.directory, decoded)
    print(json.dumps(report, allow_nan=False, indent=2))
    if not report["trigger_verified"] or (
        decoded is not None and not report["same_event_verified"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
