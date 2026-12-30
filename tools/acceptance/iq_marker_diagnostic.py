"""Compare adjacent pieces of a decoded frame without estimating a clock map."""

import numpy as np

from csi_lab.signal.iq import decode_iq8
from csi_lab.signal.iq_sync import locate_marker


def segment_levels(raw, first, length):
    """RMS levels and rail counts at native frame offsets, before lag search."""
    if (
        type(first) is not int
        or type(length) is not int
        or first < 0
        or length < 1344
        or len(raw) % 2
        or first + length > len(raw) // 2
    ):
        raise ValueError("INVALID_FRAME_BOUNDS")
    start = first + length // 2 - 640
    x = np.frombuffer(raw, np.int8, count=2 * 1280, offset=2 * start).reshape(5, 256, 2)
    power = np.sum((x.astype(np.float64) / 128.0) ** 2, axis=2).mean(axis=1)
    return {
        "dbfs": np.round(10 * np.log10(np.maximum(power, 1e-8)), 2).tolist(),
        "clipped": np.count_nonzero(
            ((x == -128) | (x == 127)).any(axis=2), axis=1
        ).tolist(),
    }


def marker_scores(
    raw_a, raw_b, order_a, order_b, first_a, first_b, length
) -> list[float]:
    """Five contiguous 256-pair windows, centred exactly as in relative_fit.

    The middle score uses the original ±32 pair search. Its four neighbours
    explain localized changes but never substitute for that marker test.
    """
    if (
        any(type(x) is not int or x < 0 for x in (first_a, first_b, length))
        or length < 1344
    ):
        raise ValueError("INVALID_FRAME_BOUNDS")

    def frame(raw, order, first):
        if len(raw) % 2 or first + length > len(raw) // 2:
            raise ValueError("INVALID_FRAME_BOUNDS")
        window = decode_iq8(raw[2 * first : 2 * (first + length)], order)
        return window[:, 0] + 1j * window[:, 1]

    left = frame(raw_a, order_a, first_a)
    right = frame(raw_b, order_b, first_b)
    mid = length // 2
    return [
        locate_marker(right[i - 32 : i + 288], left[i : i + 256])["confidence"]
        for i in range(mid - 640, mid + 640, 256)
    ]
