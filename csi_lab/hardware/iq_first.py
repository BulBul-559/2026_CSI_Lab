"""One optional IFIRST read from a frozen C5 priority-tail failure.

The command observes sentinel equality during reconstruction. Packed equality
can be a collision. Its job-wide count also covers unused guard samples.
Neither this read nor a NONE result changes the original capture verdict.
"""

import re
from itertools import pairwise

from ..iq_station_binding import STATION_TAIL as PRIORITY_TAIL
from .iq_anchor import PAIRS

_BANK = 16384
_GUARD = 32
_FIELDS = ("index", "j", "slot", "job", "offset", "used", "matches", "expected")
_N = r"[0-9]{1,10}"
# Only the full-length 16-job priority bench has this diagnostic. Bind the
# first eight reconstruction edges to IQ8CHAIN, the remaining ones to ITRACE.
_HEADER = re.compile(
    rf"IQ8CHAIN {PAIRS} step ({_N}) ready {_N} {_N} dma {_N} stop {_N} cycles {_N} "
    rf"missing ({_N}) check 0 signature ([01]) bytes {_N} {_N} "
    rf"edges ({_N}) ({_N}) ({_N}) ({_N}) tail {_N} "
    rf"third {_N} {_N} ({_N}) fourth {_N} {_N} ({_N}) "
    rf"fifth {_N} {_N} ({_N}) sixth {_N} {_N} ({_N}) "
    rf"job ({_N}) ({_N}) ({_N}) primed {_N} staged {_N} {_N} {_N} {_N} "
    r"status [A-Za-z0-9_]+ crc 00000000"
)
_INVALID = (KeyError, TypeError, ValueError, AttributeError, IndexError)


def _check(valid):
    if not valid:
        raise ValueError("IFIRST_INVALID")


def _context(item, tail, round_no):
    _check(
        type(round_no) is int
        and 0 < round_no < 2**31
        and item.get("anchor") is True
        and item.get("verified") is False
        and item.get("model", "C5") == "C5"
        and not item.get("raw")
        and not item.get("bytes")
        and "file" not in item
        and "trace_error" not in item
        and isinstance(tail, (tuple, list))
        and tuple(tail) == PRIORITY_TAIL
        and all(type(n) is int for n in tail)
    )
    header = _HEADER.fullmatch(item["receipt"])
    trace = item["trace"]
    _check(header and isinstance(trace, list) and len(trace) == len(tail))
    step, missing, signature, *edges = map(int, header.groups())
    _check(1 <= step <= 25)
    job = trace[min(max(step - 9, 0), 15)]
    _check(edges[8:] == [job["target"], job["length"], job["ready"]])
    target = PAIRS - sum(tail)
    for i, (length, row) in enumerate(zip(tail, trace, strict=True)):
        state = "DONE" if step > i + 9 else "FAIL" if step == i + 9 else "SKIP"
        ready = row["ready"]
        _check(
            all(
                type(row[k]) is int and 0 <= row[k] < 2**32
                for k in (
                    "index",
                    "length",
                    "target",
                    "expected",
                    "bytes",
                    "edge",
                    "ready",
                )
            )
            and row["index"] == i
            and row["state"] == state
            and row["target"] == target
            and row["length"] == length
            and row["expected"] == 2 * (length + _GUARD)
            and (
                row["slack"] is None
                if not ready
                else type(row["slack"]) is int and row["slack"] == target - ready
            )
            and type(row["staged"]) is bool
        )
        target += length
    return (
        step,
        missing,
        signature,
        [0, *edges[:8], *(row["edge"] for row in trace), PAIRS],
    )


def _packed_job(trace, j, slot):
    # Firmware uses the first matching later job in the same alternating
    # bank. Offsets wrap around the bank, not around the output sequence.
    if j >= 3:
        for k, row in enumerate(trace):
            if k + 9 <= j or (k + 9) % 2 != j % 2:
                continue
            offset = (slot - row["target"]) % _BANK
            expected = row["length"] + _GUARD
            if offset < expected:
                return k, offset, expected
    return None


def _parse(line, round_no, context, trace):
    match = re.fullmatch(
        rf"@IFIRST 1 {round_no} (RAW|PACKED|NONE)" + r" (-1|0|[1-9][0-9]{0,9})" * 8,
        line,
    )
    _check(match)
    source = match[1]
    numbers = tuple(map(int, match.groups()[1:]))
    index, j, slot, job, offset, used, matches, expected = numbers
    if source == "NONE":
        # Failures before reconstruction can already have a nonzero missing count.
        _check(numbers == (-1,) * 8)
    else:
        step, missing, signature, edges = context
        _check(
            step == 25
            and signature == 1
            and 0 < missing <= PAIRS
            and 1 <= j <= 24
            and all(0 < b - a <= _BANK for a, b in pairwise(edges))
            and edges[j] <= index < edges[j + 1]
            and slot == index % _BANK
            and all(row["bytes"] == row["expected"] for row in trace)
        )
        location = _packed_job(trace, j, slot)
        if source == "RAW":
            _check(numbers[3:] == (-1,) * 5 and location is None)
        else:
            # used and matches can overlap. Do not impose the success-only
            # sum rule on a failed reconstruction or infer lost sample count.
            _check(
                location == (job, offset, expected)
                and 1 <= used <= expected
                and 1 <= matches <= expected
            )
    return {
        "status": "bound",
        "source": source,
        **{
            name: None if value == -1 else value
            for name, value in zip(_FIELDS, numbers, strict=True)
        },
    }


def collect(receiver, item, tail, round_no):
    """After read_trace, try once. Never retry, re-arm or replace the error."""
    if (
        getattr(receiver, "model", None) != "C5"
        or not isinstance(item, dict)
        or "first_anomaly" in item
        or "first_anomaly_error" in item
    ):
        return
    try:
        context = _context(item, tail, round_no)
    except _INVALID:
        return
    try:
        receiver.send("IFIRST")
        line = receiver.line(0.3)
        if line == "ERR IFIRST EMPTY":
            item["first_anomaly_error"] = "IFIRST_EMPTY"
            return
        _parse(line, round_no, context, item["trace"])
    except TimeoutError:
        item["first_anomaly_error"] = "IFIRST_TIMEOUT"
    except (OSError, RuntimeError):
        item["first_anomaly_error"] = "IFIRST_IO"
    except _INVALID:
        item["first_anomaly_error"] = "IFIRST_INVALID"
    else:
        item["first_anomaly"] = line


def observation(item, tail, round_no):
    """Revalidate archived fields and never publish untrusted wire text."""
    if not isinstance(item, dict) or "first_anomaly_error" in item:
        return {"status": "rejected"}
    if "first_anomaly" not in item:
        return {"status": "missing"}
    try:
        return _parse(
            item["first_anomaly"],
            round_no,
            _context(item, tail, round_no),
            item["trace"],
        )
    except _INVALID:
        return {"status": "rejected"}
