"""Read terminal ILAT observations on the transmitter, never during the burst.

Times are on the TX clock only. The send API is asynchronous and a callback
may run before it returns. None of these timestamps measures antenna output.
"""

import re

from ..signal.iq_events import LABELS
from .iq_mode import ModeError


def _parse(line, n, index):
    match = re.fullmatch(
        rf"@ILAT {n} {index} (-1|[0-9]{{1,10}}) (-1|[0-9]{{1,10}}) (-1|[0-9]{{1,10}})",
        line,
    )
    if not match:
        raise ValueError("INVALID_ILAT")
    enter, leave, cb = map(int, match.groups())
    if not (
        enter == leave == cb == -1
        or (0 <= enter <= leave < 2**31 and (cb == -1 or enter <= cb < 2**31))
    ):
        raise ValueError("INVALID_ILAT_TIME")
    return enter, leave, cb


def collect(sender, outcome, slots):
    """Capture one bounded terminal table, excluding echoed or stale data."""
    n = outcome.get("round_no")
    total = 1 + sum(bool(x) for x in slots)
    status = outcome.get("tx_status", "")
    if not (
        outcome.get("sent") is True
        and type(n) is int
        and 0 < n < 2**31
        and isinstance(status, str)
        and re.fullmatch(
            rf"@ISTAT {n} (?:done|failed) [0-6] [0-6] {total} [A-Z_-]{{1,24}} home",
            status,
        )
    ):
        return
    try:
        sender.expect("csi")
        lines = []
        for i in range(total):
            sender.send(f"ILAT {i}")
            line = sender.line(0.35)
            _parse(line, n, i)
            lines.append(line)
        sender.expect("csi")
    except (ModeError, OSError, ValueError, RuntimeError):
        # Never interrupt raw data preservation due to an optional query.
        outcome["tx_latency_error"] = "ILAT_READ_FAILED"
        return
    outcome["tx_latency"] = lines


def _prefix(trial, verified, failure):
    if verified:
        return {
            f"D{item['slot']}" if item["kind"] == "D" else item["kind"]: (
                item["submitted_us"],
                item["callback_us"],
            )
            for item in trial["times"]
        }
    if not failure or failure["evidence"] != "bound":
        raise ValueError("UNBOUND_TIMES")
    return {
        label: (
            e["scheduled_us"] + e["submitted_delta_us"],
            -1
            if e["callback_delta_us"] is None
            else e["scheduled_us"] + e["callback_delta_us"],
        )
        for label, e in failure["events"].items()
    }


def observations(trial, slots, *, verified, failure=None):
    """Use only a prefix whose ITIME schedule has been independently checked."""
    missing = {"status": "missing", "events": {}}
    rejected = {"status": "rejected", "events": {}}
    if "tx_latency" not in trial:
        return missing
    try:
        lines = trial["tx_latency"]
        labels = ["R", *(key for key, t in zip(LABELS, slots, strict=True) if t)]
        if (
            not isinstance(lines, list)
            or len(lines) != len(labels)
            or "tx_latency_error" in trial
        ):
            return rejected
        prefix = _prefix(trial, verified, failure)
        if list(prefix) != labels[: len(prefix)] or (
            verified and len(prefix) != len(labels)
        ):
            return rejected
        rows = {}
        previous = -1
        for i, (label, line) in enumerate(zip(labels, lines, strict=True)):
            enter, leave, cb = _parse(line, trial["round_no"], i)
            if label in prefix:
                submitted, callback = prefix[label]
                if not previous <= submitted <= enter or cb != callback:
                    return rejected
            elif enter == -1:
                # Future events following a failed submission must be blank.
                continue
            elif (
                failure
                and failure["reason"] == "SEND"
                and failure["stage"] == label
                and cb == -1
                and enter >= previous
            ):
                # The API can return an error without queuing a frame.
                submitted = None
            else:
                return rejected
            rows[label] = {
                "api_enter_us": enter,
                "api_return_us": leave,
                "callback_us": cb if cb >= 0 else None,
                "submit_to_api_us": enter - submitted
                if submitted is not None
                else None,
                "api_duration_us": leave - enter,
                "api_to_callback_us": cb - enter if cb >= 0 else None,
                "callback_before_return": cb < leave if cb >= 0 else None,
                "after_return_us": cb - leave if cb >= leave else None,
            }
            previous = max(leave, cb)
        return {"status": "bound", "events": rows}
    except (TypeError, KeyError, ValueError):
        return rejected
