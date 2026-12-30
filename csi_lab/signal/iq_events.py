"""CH11 IQB1 event evidence. The only decoder input is explicit and external.

An ESP-NOW send receipt, energy rise or strong copy of a generic preamble
cannot identify a target. The external receiver-specific MPDU decode is a
trust boundary. This verifier does not demodulate HE-SU from IQ.
"""

import hashlib
import struct
import zlib
from math import ceil, floor

import numpy as np

from .iq import decode_iq8
from .iq_sync import MARKER_CONFIDENCE, align_markers, locate_marker

SAMPLES_US = 20
SEARCH_US = 400
ENERGY_DB = 6.0
LABELS = ("A", "D1", "V", "D2", "B")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def energy_windows(raw, events):
    """Candidate power in 8 us bins, in nominal sample coordinates only."""
    pairs = decode_iq8(raw, "IQ").astype(np.float64)
    pairs -= np.median(pairs, axis=0)
    n = 8 * SAMPLES_US
    powers = np.sum(pairs[: len(pairs) // n * n].reshape(-1, n * 2) ** 2, axis=1) / n
    # Fixed floor in raw integer units to avoid dividing by a silent trace.
    relative = 10 * np.log10(np.maximum(1, powers) / max(1, float(np.median(powers))))
    result = {}
    for label, event in events.items():
        center = event["offset_us"] * SAMPLES_US
        lo = (center - SEARCH_US * SAMPLES_US) // n
        hi = (center + SEARCH_US * SAMPLES_US) // n
        i = lo + int(np.argmax(relative[lo:hi]))
        result[label] = {
            "nominal_index": center,
            "peak_bin_start": i * n,
            "above_median_db": float(relative[i]),
            "energy_candidate": bool(relative[i] >= ENERGY_DB),
        }
    return result


def _frame(packet, tx, round_no, token_sha256):
    # One unencrypted, unfragmented broadcast vendor action, one 50-byte
    # element. https://docs.espressif.com/projects/esp-idf/en/stable/esp32c5/api-reference/network/esp_now.html#frame-format
    broadcast = b"\xff" * 6
    if (
        len(packet) != 93
        or packet[:2] != b"\xd0\x00"
        or packet[4:10] != broadcast
        or packet[10:16].hex() != tx
        or packet[16:22] != broadcast
        or packet[24:28] != b"\x7f\x18\xfe\x34"
        or packet[32:38] != b"\xdd\x37\x18\xfe\x34\x04"
        or packet[38] not in (1, 2)
        or packet[-4:] != struct.pack("<I", zlib.crc32(packet[:-4]))
    ):
        raise ValueError("MPDU_OR_FCS")
    magic, kind, ch, slot, seq, n, src, token = struct.unpack(
        "<4scBBBI6s32s", packet[39:-4]
    )
    if (
        magic != b"IQB1"
        or ch != 11
        or n != round_no
        or src.hex() != tx
        or not any(token)
        or digest(token) != token_sha256
    ):
        raise ValueError("WRONG_IDENTITY")
    return kind.decode("ascii"), slot, seq


def decoded_events(raw, frames, events, tx, round_no, token_sha256):
    """Check an independent decoder's complete intervals [first, end)."""
    verified = {}
    expected = {(x["kind"], x["slot"], x["seq"]): label for label, x in events.items()}
    last = 0
    for row in frames:
        p = bytes.fromhex(row["mpdu_hex"])
        key = _frame(p, tx, round_no, token_sha256)
        label = expected.get(key)
        if label is None or label in verified:
            raise ValueError("UNEXPECTED_OR_REPEATED_FRAME")
        first, end = row["first"], row["end"]
        nominal = events[label]["offset_us"] * SAMPLES_US
        if (
            type(first) is not int
            or type(end) is not int
            or not last <= first < end <= len(raw) // 2
            or abs(first - nominal) > SEARCH_US * SAMPLES_US
            or not 1024 <= end - first <= 500 * SAMPLES_US
            or row["complete"] is not True
            or row["ambiguous"] is not False
            or type(row["confidence"]) not in (float, int)
            or not 0.8 <= row["confidence"] <= 1
            or digest(raw[2 * first : 2 * end]) != row["slice_sha256"]
        ):
            raise ValueError("INVALID_OR_PARTIAL_INTERVAL")
        segment = decode_iq8(raw[2 * first : 2 * end], "IQ")
        if not np.any(segment != segment[0]):
            raise ValueError("CONSTANT_INTERVAL")
        verified[label] = {
            "first": first,
            "end": end,
            "confidence": row["confidence"],
            "mpdu_sha256": digest(p),
            "slice_sha256": row["slice_sha256"],
        }
        last = end
    return verified


def component_order(frames, *, required=True):
    """One interpretation per receiver, from decoded frames only, never energy."""
    if not frames:
        return None
    if not required and all("order" not in row for row in frames):
        return None
    order = frames[0].get("order")
    if order not in ("IQ", "QI") or any(row.get("order") != order for row in frames):
        raise ValueError("INCONSISTENT_COMPONENT_ORDER")
    return order


def alignment_issue(fit):
    """Report the first failed marker without board IDs or raw search windows."""
    issue = {"error": fit["error"]} if "error" in fit else {}
    if issue.get("error") == "MARKER_AMBIGUOUS_OR_WEAK":
        for label in ("A", "B", "V"):
            hit = fit["matches"].get(label)
            if hit is not None and "reference_index" not in hit:
                issue.update(
                    failed_marker=label,
                    confidence=hit["confidence"],
                    threshold=MARKER_CONFIDENCE,
                )
                break
    return issue


def relative_fit(samples, decoded, targets, *, orders=None):
    """Refine identified marker locations only. Never certify ADC simultaneity."""
    first, second = samples
    a, b = decoded[first], decoded[second]
    marks, waveforms = {}, {}
    out = {
        "reference": first,
        "peer": second,
        "matches": marks,
        "relative_fit_supported": False,
    }

    # Legacy two-C5 evidence used one common order. A simultaneous I/Q swap
    # preserves correlation magnitude; swapping only one side does not.
    if orders is None:
        orders = dict.fromkeys(samples, "IQ")
    if set(orders) != set(samples) or any(
        o not in ("IQ", "QI") for o in orders.values()
    ):
        raise ValueError("INCONSISTENT_COMPONENT_ORDER")

    # Search only in an identified frame, around its centre.
    def snippet(mac, frame, pad):
        start = (frame["first"] + frame["end"]) // 2 - 128 - pad
        data = decode_iq8(
            samples[mac][2 * start : 2 * (start + 256 + 2 * pad)], orders[mac]
        )
        return start, data[:, 0] + 1j * data[:, 1]

    left, right = {}, {}
    for label in ("A", "B", "V"):
        if (
            label not in a
            or label not in b
            or a[label]["mpdu_sha256"] != b[label]["mpdu_sha256"]
            or a[label]["slice_sha256"] == b[label]["slice_sha256"]
        ):
            out["error"] = "MARKER_UNCONFIRMED"
            return out

        x, ref = snippet(first, a[label], 0)
        y, search = snippet(second, b[label], 32)
        if any(
            locate_marker(ref, previous)["confidence"] >= MARKER_CONFIDENCE
            for previous in waveforms.values()
        ):
            out["error"] = "MARKERS_NOT_DISTINCT"
            return out
        waveforms[label] = ref
        hit = locate_marker(search, ref)
        offset = hit.pop("index")
        marks[label] = hit
        if offset is None:
            out["error"] = "MARKER_AMBIGUOUS_OR_WEAK"
            return out
        left[label] = x
        right[label] = y + offset
        hit.update(reference_index=x, peer_index=y + offset)
    fit = align_markers(left, right)
    out["fit"] = fit
    if not fit["verified"]:
        out["error"] = "DRIFT_OR_V_RESIDUAL"
        return out
    scale, bias = fit["scale"], fit["offset_samples"]
    lo = max(0, ceil(-bias / scale))
    hi = min(
        len(samples[first]) // 2, floor((len(samples[second]) // 2 - bias) / scale)
    )
    for label in targets:
        if not lo <= a[label]["first"] < a[label]["end"] <= hi or any(
            abs(a[label][k] * scale + bias - b[label][k]) > 3 for k in ("first", "end")
        ):
            out["error"] = "TARGET_TIME_MISMATCH"
            return out
    out.update(
        relative_fit_supported=True,
        reference_common_interval=[lo, hi],
        common_samples=hi - lo,
    )
    return out
