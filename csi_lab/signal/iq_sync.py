"""Independent IQ event checks. No resampling or alteration of recorded data."""

from itertools import pairwise
from math import ceil, floor, isfinite

import numpy as np

MARKER_CONFIDENCE = 0.80


def locate_marker(
    samples, template, *, confidence=MARKER_CONFIDENCE, ambiguity_ratio=0.90
):
    """Normalized complex correlation in a supplied search region.

    The caller must provide the expected *identified* marker waveform, not
    a generic preamble. Multiple comparable peaks are deliberately unusable.
    """
    x, y = (np.asarray(a, dtype=np.complex128) for a in (samples, template))
    if (
        x.ndim != 1
        or y.ndim != 1
        or not 2 <= y.size <= x.size
        or not np.isfinite(x).all()
        or not np.isfinite(y).all()
        or not 0 < confidence <= 1
        or not 0 < ambiguity_ratio <= 1
    ):
        raise ValueError("标记模板或搜索窗无效")
    template_power = np.vdot(y, y).real
    if template_power == 0:
        raise ValueError("无法用空模板定位")
    energy = np.r_[0, np.cumsum(abs(x) ** 2)]
    denom = np.sqrt(
        np.maximum(0, energy[y.size :] - energy[: -y.size]) * template_power
    )
    norm = np.divide(
        np.abs(np.correlate(x, y, "valid")),
        denom,
        where=denom > 0,
        out=np.zeros_like(denom),
    )
    best = int(np.argmax(norm))
    score = min(1.0, float(norm[best]))
    norm[best] = 0
    ambiguous = bool(score > 0 and norm.max() >= ambiguity_ratio * score)
    return {
        "index": best if score >= confidence and not ambiguous else None,
        "confidence": score,
        "ambiguous": ambiguous,
    }


def align_markers(
    reference, observed, *, max_residual_samples=1.0, max_drift_ppm=100.0
):
    """Fit y=a*x+b on A,B only. V is never an input to the fit."""
    for marks in (reference, observed):
        if (
            not all(
                name in marks
                and isinstance(marks[name], (int, float))
                and isfinite(marks[name])
                for name in ("A", "V", "B")
            )
            or not 0 <= marks["A"] < marks["V"] < marks["B"]
        ):
            raise ValueError("标记位置缺失、无效或顺序错误")
    a = (observed["B"] - observed["A"]) / (reference["B"] - reference["A"])
    b = observed["A"] - a * reference["A"]
    residual = observed["V"] - (a * reference["V"] + b)
    drift = (a - 1) * 1e6
    return {
        "scale": a,
        "offset_samples": b,
        "drift_ppm": drift,
        "validation_residual_samples": residual,
        "verified": abs(residual) <= max_residual_samples
        and abs(drift) <= max_drift_ppm,
    }


def _observations(events, stream, confidence):
    records = {}
    for row in stream["observations"]:
        key = row["event_id"]
        records.setdefault(key, []).append(row)
    markers, targets = {}, {}
    for event in events:
        hits = records.get(event["event_id"], [])
        if len(hits) != 1:
            continue
        hit = hits[0]
        first = hit["first"]
        end = hit["end"]
        if not (
            0 <= first < end <= stream["sample_count"]
            and confidence <= hit["confidence"] <= 1
            and hit["ambiguous"] is False
        ):
            continue
        if event["kind"] == "marker":
            markers[event["label"]] = first
        elif (
            abs(end - first - event["duration_us"] * stream["sample_rate_hz"] / 1e6)
            <= 2
        ):
            targets[event["event_id"]] = (first, end)
    return markers, targets


def assess_round(
    receipt,
    streams,
    *,
    min_confidence=0.80,
    max_residual_samples=1.0,
    max_drift_ppm=100.0,
):
    """Check a complete scheduled group against identified per-Rx observations.

    Never infer a same-event hit from the Tx callback or from energy. Keep
    partial and failed groups in the report, including unknown alignment.
    """
    errors = {}
    rx = receipt["receivers"]
    events = receipt["events"]
    expected = [e["event_id"] for e in events if e["kind"] == "target"]
    targets = {}
    markers = {}
    fits = {}
    if not rx or not expected:
        raise ValueError("同目标验证要求完整的主动计划")
    event_ids = [e["event_id"] for e in events]
    schedule_ok = (
        receipt["authorized"]
        and receipt["expected_event_ids"] == event_ids
        and len(set(event_ids)) == len(event_ids)
        and all(
            e["air_us"] is not None
            and e["start_us"] <= e["air_us"]
            and e["air_us"] + e["duration_us"] <= e["end_deadline_us"]
            for e in events
        )
        and all(
            x["air_us"] + x["duration_us"] <= y["air_us"] for x, y in pairwise(events)
        )
    )
    for key, config in rx.items():
        stream = streams.get(key)
        if not stream:
            errors[key] = "RX_MISSING"
            continue
        if (
            stream["round_id"] != receipt["round_id"]
            or stream["plan_hash"] != receipt["plan_hash"]
            or stream["boot_id"] != config["boot_id"]
            or not config["triggered"]
        ):
            errors[key] = "WRONG_ROUND"
            continue
        if (
            not stream["complete"]
            or stream["sample_count"] != config["sample_count"]
            or stream["sample_rate_hz"] != config["sample_rate_hz"]
        ):
            errors[key] = "IQ_DATA_GAP"
            continue
        marks, hits = _observations(events, stream, min_confidence)
        if len(hits) != len(expected) or any(
            hits[a][1] > hits[b][0] for a, b in pairwise(expected)
        ):
            errors[key] = "TARGET_UNCONFIRMED"
            continue
        targets[key] = hits
        markers[key] = marks
    tx_ok = schedule_ok and all(e["status"] == "sent" for e in events)
    same_event = (
        schedule_ok
        and len(targets) == len(rx)
        and all(e["status"] == "sent" for e in events if e["kind"] == "target")
    )
    first = next(iter(rx))
    lower, upper = 0, rx[first]["sample_count"]
    if same_event and len(rx) > 1:
        for key in rx:
            try:
                fit = align_markers(
                    markers[first],
                    markers[key],
                    max_residual_samples=max_residual_samples,
                    max_drift_ppm=max_drift_ppm,
                )
            except ValueError:
                errors[key] = "MARKER_UNCONFIRMED"
                continue
            fits[key] = fit
            if not fit["verified"]:
                errors[key] = "ALIGNMENT_UNVERIFIED"
                continue
            scale, bias = fit["scale"], fit["offset_samples"]
            lower = max(lower, ceil(-bias / scale))
            upper = min(upper, floor((rx[key]["sample_count"] - bias) / scale))
            # A matching ID outside the common timeline is not the same event.
            for event_id in expected:
                if any(
                    abs(y - (x * scale + bias)) > 2 + max_residual_samples
                    for x, y in zip(
                        targets[first][event_id], targets[key][event_id], strict=True
                    )
                ):
                    errors[key] = "TARGET_TIME_MISMATCH"
                    same_event = False
    marker_ok = (
        tx_ok
        and len(rx) > 1
        and len(fits) == len(rx)
        and all(f["verified"] for f in fits.values())
    )
    overlap = (
        upper - lower
        if (marker_ok or len(rx) == 1) and same_event and upper > lower
        else None
    )
    aligned = bool(marker_ok and overlap)
    return {
        "tx_ok": tx_ok,
        "same_event": same_event,
        "aligned": aligned,
        "common_samples": overlap,
        "reference_receiver": first,
        "fits": fits,
        "errors": errors,
        "passed": tx_ok
        and same_event
        and (receipt["required"] == "same_event" or aligned),
        "thresholds": {
            "min_confidence": min_confidence,
            "max_residual_samples": max_residual_samples,
            "max_drift_ppm": max_drift_ppm,
        },
    }
