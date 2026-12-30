"""Offline timing clues from the legacy OFDM training in a 20 MHz IQ8 window.

HE, HT and legacy frames share this prefix. A match cannot establish HE format,
sender, MPDU, event label, clock alignment, absolute time or wire I/Q order.
Indices are zero-based sample pairs. CFO sign refers to the tested order only.
"""

import numpy as np

from .iq import decode_iq8
from .iq_events import SAMPLES_US, SEARCH_US, energy_windows

RATE = SAMPLES_US * 1_000_000
PREFIX = 320
MAX_PAIRS = 179456
# Diagnostic thresholds, not calibrated probabilities or acceptance gates.
MIN_REPEAT = 0.48
MIN_SHORT = 0.25
MIN_LONG = 0.36
AMBIGUOUS_RATIO = 0.85
MAX_GROUPS = 8
SPACING_TOLERANCE_US = 200


def _templates():
    # IEEE Std 802.11a-1999 §17.3.3, equations (6) and (8), k=-26..26.
    # https://labs.ece.uw.edu/funlab/802/802.11a-1999.pdf#page=21
    tones = np.zeros(64, dtype=complex)
    tones[np.r_[-24:0:4, 4:28:4]] = np.array(
        [1, -1, 1, -1, -1, 1, -1, -1, 1, 1, 1, 1]
    ) * (1 + 1j)
    short = np.fft.ifft(tones)[:16]
    tones[np.arange(-26, 27)] = [
        1,
        1,
        -1,
        -1,
        1,
        1,
        -1,
        1,
        -1,
        1,
        1,
        1,
        1,
        1,
        1,
        -1,
        -1,
        1,
        1,
        -1,
        1,
        -1,
        1,
        1,
        1,
        1,
        0,
        1,
        -1,
        -1,
        1,
        1,
        -1,
        1,
        -1,
        1,
        -1,
        -1,
        -1,
        -1,
        -1,
        1,
        1,
        -1,
        -1,
        1,
        -1,
        1,
        -1,
        1,
        1,
        1,
        1,
    ]
    long = np.fft.ifft(tones)
    return short / np.linalg.norm(short) * 4, long / np.linalg.norm(long) * 8


_SHORT, _LONG = _templates()


def _sum(x, width):
    prefix = np.cumsum(np.r_[0, x])
    return prefix[width:] - prefix[:-width]


def _repeat(x, lag, width):
    """Symmetric power normalization suppresses spurious peaks at burst edges."""
    left, right = x[:-lag], x[lag:]
    summed = _sum(np.conj(left) * right, width)
    energy = _sum(np.abs(left) ** 2 + np.abs(right) ** 2, width)
    return 2 * summed / np.maximum(energy, 1.0)


def _match(rows, ref):
    numerator = np.abs(np.sum(rows * np.conj(ref), axis=1))
    denominator = np.sqrt(np.sum(np.abs(rows) ** 2, axis=1)) * np.linalg.norm(ref)
    return np.minimum(1.0, numerator / np.maximum(denominator, 1e-9))


def _scan(x, *, dual_ltf=False):
    n = len(x) - PREFIX + 1
    # Exclude the first short training period to allow for AGC settling.
    s = _repeat(x, 16, 128)[16 : 16 + n]
    l = _repeat(x, 64, 96)[160 : 160 + n]
    normal = (np.abs(s) >= MIN_REPEAT) & (np.abs(l) >= MIN_REPEAT)
    # Optional second search over the entire recording. A transient during
    # short training may suppress its repetition despite two clear long
    # symbols. Require both of those symbols AND a matching short reference.
    mask = normal
    if dual_ltf:
        mask = normal | ((np.abs(l) >= 0.95) & (np.abs(s) >= 0.25))
    eligible = np.flatnonzero(mask)
    score = np.zeros(n)
    detail = {}
    t = np.arange(PREFIX)
    for i in range(0, len(eligible), 512):
        k = eligible[i : i + 512]
        # Coarse 16-sample phase resolves the integer ambiguity of the
        # 64-sample L-LTF estimate. The unambiguous range is ±625 kHz.
        coarse = np.angle(s[k]) / 16
        rad = coarse + np.angle(l[k] * np.exp(-64j * coarse)) / 64
        if dual_ltf:
            # The extra branch uses only the unambiguous inner ±156.25 kHz.
            rad = np.where(normal[k], rad, np.angle(l[k]) / 64)
        rows = x[k[:, None] + t] * np.exp(-1j * rad[:, None] * t)
        short = _match(rows[:, 16:160], np.tile(_SHORT, 9))
        long1 = _match(rows[:, 192:256], _LONG)
        long2 = _match(rows[:, 256:320], _LONG)
        weaker = np.minimum(long1, long2)
        # Both training symbols must match at the same delay. Require the
        # short reference separately so a tone or arbitrary repetition fails.
        matches = normal[k] & (short >= MIN_SHORT) & (weaker >= MIN_LONG)
        if dual_ltf:
            matches |= (~normal[k]) & (short >= 0.35) & (weaker >= 0.70)
        for j in np.flatnonzero(matches):
            pos = int(k[j])
            strength = float(np.sqrt(short[j] * weaker[j] * abs(s[pos]) * abs(l[pos])))
            score[pos] = strength
            detail[pos] = {
                "first": pos,
                "score": strength,
                "cfo_hz": float(rad[j] * RATE / (2 * np.pi)),
                "stf_repeat": float(abs(s[pos])),
                "ltf_repeat": float(abs(l[pos])),
                "stf_match": float(short[j]),
                "ltf_matches": [float(long1[j]), float(long2[j])],
            }
    padded = np.pad(score, 1)
    maxima = np.flatnonzero((score > padded[:-2]) & (score >= padded[2:]))
    return [detail[int(pos)] for pos in maxima]


def _groups(peaks):
    # The 32-sample GI is a conservative grouping scale, not proof of echoes.
    # Never force a comparable pair of peaks into a single timing decision.
    clusters = []
    for hit in peaks:
        if not clusters or hit["first"] - clusters[-1][0]["first"] > 32:
            clusters.append([])
        clusters[-1].append(hit)
    groups = []
    for hits in clusters:
        hits.sort(key=lambda h: h["score"], reverse=True)
        best = hits[0]
        ratio = hits[1]["score"] / best["score"] if len(hits) > 1 else 0.0
        groups.append(
            {
                **best,
                "ambiguous": bool(ratio >= AMBIGUOUS_RATIO),
                "secondary_ratio": ratio,
                "nearby_peaks": [
                    {"delta_samples": h["first"] - best["first"], "score": h["score"]}
                    for h in hits[1:5]
                ],
            }
        )
    return groups


def _window(groups, nominal, margin):
    selected = [g for g in groups if abs(g["first"] - nominal) <= margin]
    first = None
    if not selected:
        status = "missing"
    elif len(selected) > 1:
        separate = selected[-1]["first"] - selected[0]["first"] >= PREFIX
        status = "repeated_candidate" if separate else "ambiguous_peaks"
    elif selected[0]["ambiguous"]:
        status = "ambiguous_paths"
    else:
        first = selected[0]["first"]
        status = "multipath_candidate" if selected[0]["nearby_peaks"] else "candidate"
    return {
        "status": status,
        "first": first,
        "offset_us": (first - nominal) / SAMPLES_US if first is not None else None,
        "group_count": len(selected),
        "groups": selected[:MAX_GROUPS],
    }


def _spacing(groups, centers, length):
    """A separate full-window hypothesis when nominal sample zero is uncertain.

    Try every possible first preamble, never just the strongest. A minimal
    complete pattern spans three slots. Compare every slot to the first, in
    order, allowing the bench submission budget. No clock fit or relabeling.
    """
    if len(centers) < 3:
        return {"status": "insufficient_slots"}
    proposed = []
    first = min(centers.values())
    tolerance = SPACING_TOLERANCE_US * SAMPLES_US
    for anchor in groups:
        shift = anchor["first"] - first
        if max(centers.values()) + shift - tolerance + PREFIX > length:
            continue
        hits = {
            label: [g for g in groups if abs(g["first"] - center - shift) <= tolerance]
            for label, center in centers.items()
        }
        if not all(hits.values()):
            continue
        if proposed or any(len(gs) != 1 or gs[0]["ambiguous"] for gs in hits.values()):
            return {"status": "ambiguous_sequence"}
        proposed.append({label: gs[0] for label, gs in hits.items()})
    if not proposed:
        return {"status": "no_complete_sequence"}
    hits = proposed[0]
    offsets = {label: g["first"] - centers[label] for label, g in hits.items()}
    return {
        "status": "spacing_candidate",
        "median_shift_us": float(np.median(list(offsets.values()))) / SAMPLES_US,
        "spread_us": (max(offsets.values()) - min(offsets.values())) / SAMPLES_US,
        "candidates": {
            k: {
                "first": g["first"],
                "offset_us": offsets[k] / SAMPLES_US,
                "score": g["score"],
                "cfo_hz": g["cfo_hz"],
            }
            for k, g in hits.items()
        },
    }


def preamble_windows(raw: bytes, events: dict, order: str = "both") -> dict:
    """Scan the full C5 window and report schedule proximity without relabeling data."""
    if order not in ("both", "IQ", "QI") or not 2 * PREFIX <= len(raw) <= 2 * MAX_PAIRS:
        raise ValueError("需要 20 MSa/s 的 C5 IQ8 快照及 IQ、QI 或 both")
    pairs = decode_iq8(raw, "IQ").astype(np.float64)
    if not isinstance(events, dict) or not 1 <= len(events) <= 5:
        raise ValueError("需要 1 到 5 个互不重叠的计划时隙")
    centers = {}
    margin = SEARCH_US * SAMPLES_US
    for label, event in events.items():
        us = event.get("offset_us") if isinstance(event, dict) else None
        if type(us) is not int or not isinstance(label, str) or not label:
            raise ValueError("时隙名称或位置无效")
        center = us * SAMPLES_US
        if (
            center < margin
            or center + margin + PREFIX > len(pairs)
            or any(abs(center - prev) <= 2 * margin for prev in centers.values())
        ):
            raise ValueError("时隙重叠或超出有效样本范围")
        centers[label] = center
    pairs -= np.median(pairs, axis=0)
    views = {}
    for mode in ("IQ", "QI") if order == "both" else (order,):
        i, q = pairs.T if mode == "IQ" else pairs.T[::-1]
        groups = _groups(_scan(i + 1j * q))
        outside = [
            g
            for g in groups
            if all(abs(g["first"] - c) > margin for c in centers.values())
        ]
        views[mode] = {
            "slots": {k: _window(groups, c, margin) for k, c in centers.items()},
            "spacing": _spacing(groups, centers, len(pairs)),
            "outside_count": len(outside),
            "outside": outside[:MAX_GROUPS],
        }
    status = {}
    for k in centers:
        possible = [m for m, v in views.items() if v["slots"][k]["group_count"]]
        if len(possible) == 1:
            mode = possible[0]
            row = views[mode]["slots"][k]
            status[k] = {
                "status": row["status"],
                "first": row["first"],
                "order_hint": mode,
            }
        else:
            status[k] = {
                "status": "ambiguous_order" if possible else "missing",
                "first": None,
                "order_hint": None,
            }
    return {
        "sample_count": len(pairs),
        "rate_hz": RATE,
        "thresholds": {
            "min_repeat": MIN_REPEAT,
            "min_short": MIN_SHORT,
            "min_long": MIN_LONG,
            "ambiguous_ratio": AMBIGUOUS_RATIO,
            "search_us": SEARCH_US,
            "spacing_tolerance_us": SPACING_TOLERANCE_US,
        },
        "order_verified": False,
        "format_verified": False,
        "same_event_verified": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "energy": energy_windows(raw, events),
        "timing": status,
        "orders": views,
    }
