"""Offline candidate alignment from independently identified IQB1 frames.

Inputs must come from the existing full-frame decoder audit. This experiment
does not decode frames, issue acceptance evidence, or change the acquisition.
"""

import re
from collections import Counter
from math import ceil, floor

import numpy as np

from .iq import decode_iq8
from .iq_events import LABELS, SAMPLES_US, digest
from .iq_sync import align_markers, locate_marker

_MARKERS = ("A", "B", "V")
_COUNT, _LENGTH, _PAD = 5, 256, 32
_MINIMUM, _PEAK, _AMBIGUITY = 4, 0.8, 0.9
_DRIFT, _RESIDUAL, _ENDPOINT = 100.0, 1.0, 3.0
_SPAN = _COUNT * _LENGTH


def _confirmed(raw, frame):
    """Recheck the binding of a decoded interval to the original IQ8 bytes."""
    if not isinstance(frame, dict):
        return False
    start, end = frame.get("first"), frame.get("end")
    quality = frame.get("confidence")
    return (
        type(start) is int
        and type(end) is int
        and 0 <= start < end <= len(raw) // 2
        and 1024 <= end - start <= 500 * SAMPLES_US
        and type(quality) in (int, float)
        and _PEAK <= quality <= 1
        and isinstance(frame.get("mpdu_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", frame["mpdu_sha256"])
        and frame.get("slice_sha256") == digest(raw[2 * start : 2 * end])
        and raw[2 * start : 2 * end] != raw[2 * start : 2 * start + 2] * (end - start)
    )


def _pair(samples, decoded, label):
    a, b = (decoded[m].get(label) for m in samples)
    if not all(_confirmed(samples[m], f) for m, f in zip(samples, (a, b), strict=True)):
        return None
    if (
        a["mpdu_sha256"] != b["mpdu_sha256"]
        or a["slice_sha256"] == b["slice_sha256"]
        or abs((a["end"] - a["first"]) - (b["end"] - b["first"])) > 2
    ):
        return None
    return a, b


def _window(raw, frame, order):
    start = (frame["first"] + frame["end"]) // 2 - _SPAN // 2
    # Never borrow data from another frame, even for the outermost search.
    if start - _PAD < frame["first"] or start + _SPAN + _PAD > frame["end"]:
        return None
    z = decode_iq8(raw[2 * (start - _PAD) : 2 * (start + _SPAN + _PAD)], order)
    return start, z[:, 0] + 1j * z[:, 1]


def _segment(label, i, windows, error):
    row = {
        "segment": i,
        "reference_index": None,
        "peer_index": None,
        "shift_samples": None,
        "confidence": None,
        "ambiguous": None,
        "accepted": False,
        "error": error,
    }
    if error:
        return row
    (x, left), (y, right) = windows[label]
    start = i * _LENGTH
    row["reference_index"] = x + start
    ref = left[start + _PAD : start + _PAD + _LENGTH]
    search = slice(start, start + _LENGTH + 2 * _PAD)
    if not np.any(ref != ref[0]):
        return {**row, "error": "CONSTANT_SEGMENT"}
    hit = locate_marker(
        right[search], ref, confidence=_PEAK, ambiguity_ratio=_AMBIGUITY
    )
    row.update(confidence=hit["confidence"], ambiguous=hit["ambiguous"])
    if hit["index"] is not None:
        shift = hit["index"] - _PAD
        row.update(shift_samples=shift, peer_index=y + start + shift)
    # A periodic or shared section of a frame is not distinguishing evidence.
    # Search other markers at the same interior position, including zero lag.
    peer = right[start + _PAD : start + _PAD + _LENGTH]
    if any(
        locate_marker(other[side][1][search], template)["confidence"] >= _PEAK
        for other_label, other in windows.items()
        if other_label != label
        for side, template in enumerate((ref, peer))
        if np.any(template != template[0])
    ):
        row["error"] = "MARKERS_NOT_DISTINCT"
    elif hit["index"] is None:
        row["error"] = "AMBIGUOUS_PEAK" if hit["ambiguous"] else "WEAK_PEAK"
    return row


def _match(label, windows, error):
    match = {
        "reference_index": None,
        "peer_index": None,
        "agreement": 0,
        "shift_samples": None,
        "error": error,
        "segments": [],
    }
    rows = match["segments"] = [
        _segment(label, i, windows, error) for i in range(_COUNT)
    ]
    if error:
        return match
    counts = Counter(r["shift_samples"] for r in rows if not r["error"])
    best = max(counts.values(), default=0)
    match["agreement"] = best
    # Preserve the original central-marker distinction check even when four
    # other sections agree. Do not choose a winner in a split vote.
    if (
        rows[_COUNT // 2]["error"] == "MARKERS_NOT_DISTINCT"
        or sum(r["error"] == "MARKERS_NOT_DISTINCT" for r in rows) > 1
    ):
        match["error"] = "MARKERS_NOT_DISTINCT"
    elif best < _MINIMUM:
        match["error"] = "INSUFFICIENT_SEGMENT_AGREEMENT"
    else:
        shift = counts.most_common(1)[0][0]
        match.update(
            shift_samples=shift,
            reference_index=windows[label][0][0] + (_COUNT // 2) * _LENGTH,
            peer_index=windows[label][1][0] + (_COUNT // 2) * _LENGTH + shift,
        )
    for row in rows:
        if not row["error"]:
            if match["error"]:
                row["error"] = match["error"]
            elif row["shift_samples"] != match["shift_samples"]:
                row["error"] = "DISAGREEING_PEAK"
            else:
                row["accepted"] = True
    return match


def assess_consensus(samples, decoded, targets, *, orders):
    """Propose a map from the first receiver's sample indices to the second's.

    Five contiguous blocks cast exact integer lag votes; no target or V sample
    is used to select, regress, shift or re-fit A and B. The common interval
    is zero-based and end-exclusive. This result is diagnostic only.
    """
    if (
        len(samples) != 2
        or set(decoded) != set(samples)
        or not all(
            isinstance(v, bytes) and v and len(v) % 2 == 0 for v in samples.values()
        )
    ):
        raise ValueError("INVALID_RECEIVER_PAIR")
    if (
        not isinstance(orders, dict)
        or set(orders) != set(samples)
        or any(v not in ("IQ", "QI") for v in orders.values())
    ):
        raise ValueError("INCONSISTENT_COMPONENT_ORDER")
    targets = tuple(targets)
    if targets not in (("D1",), ("D1", "D2")):
        raise ValueError("INVALID_TARGET_SET")
    first, second = samples
    errors = []
    out = {
        "method": "iq-marker-consensus/1",
        "diagnostic_only": True,
        "candidate_supported": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "thresholds": {
            "segments": _COUNT,
            "segment_samples": _LENGTH,
            "search_samples": _PAD,
            "minimum_agreement": _MINIMUM,
            "min_confidence": _PEAK,
            "ambiguity_ratio": _AMBIGUITY,
            "max_drift_ppm": _DRIFT,
            "max_validation_residual_samples": _RESIDUAL,
            "max_endpoint_residual_samples": _ENDPOINT,
        },
        "matches": {},
        "targets": {},
        "fit": None,
        "errors": errors,
        "error": None,
        "reference_common_interval": None,
        "common_samples": None,
    }

    def fail(code):
        if code not in errors:
            errors.append(code)
        out["error"] = errors[0]

    expected = (*_MARKERS, *targets)
    pairs = {key: _pair(samples, decoded, key) for key in expected}
    known = [p[0]["mpdu_sha256"] for p in pairs.values() if p]
    if len(known) != len(set(known)):
        fail("REPEATED_IDENTITY")
    for i, mac in enumerate(samples):
        if set(decoded[mac]) - set(expected):
            fail("UNEXPECTED_FRAME")
        last = 0
        for key in LABELS:
            if pair := pairs.get(key):
                if pair[i]["first"] < last:
                    fail("FRAME_ORDER_OR_OVERLAP")
                last = pair[i]["end"]
    windows, invalid = {}, {}
    for label in _MARKERS:
        if not (pair := pairs[label]):
            invalid[label] = "MARKER_UNCONFIRMED"
            continue
        spans = tuple(
            _window(samples[m], frame, orders[m])
            for m, frame in zip(samples, pair, strict=True)
        )
        if any(s is None for s in spans):
            invalid[label] = "MARKER_WINDOW_TOO_SHORT"
        else:
            windows[label] = spans
    for label in _MARKERS:
        match = out["matches"][label] = _match(label, windows, invalid.get(label))
        if match["error"]:
            fail(match["error"])
    for label in targets:
        target = out["targets"][label] = {
            "first_residual_samples": None,
            "end_residual_samples": None,
            "error": None,
        }
        if not pairs[label]:
            target["error"] = "TARGET_UNCONFIRMED"
            fail(target["error"])
    if errors:
        return out
    left = {k: v["reference_index"] for k, v in out["matches"].items()}
    right = {k: v["peer_index"] for k, v in out["matches"].items()}
    fit = out["fit"] = align_markers(
        left, right, max_residual_samples=_RESIDUAL, max_drift_ppm=_DRIFT
    )
    if not fit["verified"]:
        fail("DRIFT_OR_V_RESIDUAL")
    scale, bias = fit["scale"], fit["offset_samples"]
    lo = max(0, ceil(-bias / scale))
    hi = min(
        len(samples[first]) // 2, floor((len(samples[second]) // 2 - bias) / scale)
    )
    if hi <= lo:
        fail("NO_COMMON_INTERVAL")
    for label in targets:
        a, b = pairs[label]
        hit = out["targets"][label]
        residuals = {k: b[k] - (a[k] * scale + bias) for k in ("first", "end")}
        hit.update(
            first_residual_samples=residuals["first"],
            end_residual_samples=residuals["end"],
        )
        if (
            not lo <= a["first"] < a["end"] <= hi
            or max(abs(n) for n in residuals.values()) > _ENDPOINT
        ):
            hit["error"] = "TARGET_TIME_MISMATCH"
            fail(hit["error"])
    if not errors:
        out.update(
            candidate_supported=True,
            reference_common_interval=[lo, hi],
            common_samples=hi - lo,
        )
    return out
