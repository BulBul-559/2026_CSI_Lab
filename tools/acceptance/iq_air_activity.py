"""Read-only IQB1 receiver activity around independently decoded preambles.

Pass trusted batch roots or round directories. Use one --partial EXCHANGE per
failed-round decode. --dual-ltf selects decoder-dual-ltf for conventional
rounds. Receiver power cannot identify a transmitter, measure TX CCA/backoff,
prove a cause for delays or establish synchronisation.
"""

import argparse
import json
from itertools import groupby
from pathlib import Path

import numpy as np

from csi_lab.signal.iq import decode_iq8
from csi_lab.signal.iq_events import ENERGY_DB, LABELS, SAMPLES_US

from . import iq_anchor_report as report
from .iq_anchor import fingerprint
from .iq_events import _read_rx, _require
from .iq_he import _read
from .iq_timing_view import _locations, _sent

_BIN_US = 8
_BIN = SAMPLES_US * _BIN_US
_GUARD_US = 16
_BEFORE_US = 256
_MIN_REFERENCE = 64
_GUARD = _GUARD_US * SAMPLES_US


def _bins(raw, hits):
    """Same integer IQ8 metric for IQ and QI, independent of phase or DC."""
    pairs = decode_iq8(raw, "IQ")
    count = len(pairs) // _BIN
    bins = pairs[: count * _BIN].reshape(count, _BIN, 2)
    power = bins.var(axis=1, dtype=np.float64).sum(axis=1)
    clipped = ((bins == -128) | (bins == 127)).any(axis=(1, 2))
    starts = np.arange(count) * _BIN
    own = np.zeros(count, dtype=bool)
    for hit in hits.values():
        # Discard any bin intersecting a decoded frame or either guard.
        own |= (starts + _BIN > hit["first"] - _GUARD) & (starts < hit["end"] + _GUARD)
    valid = ~(own | clipped) & (power > 0)
    baseline = None
    if np.count_nonzero(valid) >= _MIN_REFERENCE:
        baseline = float(np.percentile(power[valid], 10))
    relative = np.full(count, np.nan)
    if baseline is not None:
        relative[valid] = 10 * np.log10(power[valid] / baseline)
    return {
        "reference_power_counts2": baseline,
        "reference_bins": int(valid.sum()),
        "masked_bins": int(own.sum()),
        "clipped_bins": int((~own & clipped).sum()),
        "constant_bins": int((~own & ~clipped & (power == 0)).sum()),
        "trailing_pairs": len(pairs) % _BIN,
    }, relative


def _window(relative, start, stop):
    """Zero-based pair indices, right-open. Do not bridge unknown bins."""
    if stop <= start:
        return None
    lo = max(0, -(-start // _BIN))
    hi = min(len(relative), max(0, stop // _BIN))
    bins = relative[lo:hi]
    values = bins[np.isfinite(bins)]
    active = bins >= ENERGY_DB
    return {
        "start_pair": max(0, start),
        "end_pair": stop,
        "bins": len(bins),
        "usable_bins": len(values),
        "above_fraction": None
        if not len(values)
        else round(float(active.sum()) / len(values), 5),
        "longest_above_us": (
            _BIN_US
            * max(
                (sum(run) for high, run in groupby(active.tolist()) if high), default=0
            )
            if len(values)
            else None
        ),
        "median_above_reference_db": round(float(np.median(values)), 3)
        if len(values)
        else None,
    }


def _receiver(raw, model, hits, slots, submitted):
    # A missed, submitted IQB1 frame could be mistaken for background activity.
    missing = [k for k in submitted if k not in hits]
    _require(not set(hits).difference(submitted), "UNSUBMITTED_FRAME")
    if missing or not hits:
        return {
            "model": model,
            "status": "incomplete_decode",
            "missing": missing,
            "frames": {},
        }
    stats, relative = _bins(raw, hits)
    frames = {}
    for label, hit in hits.items():
        nominal = slots[label] * SAMPLES_US
        first = hit["first"]
        prior_end = first - _GUARD
        before = _BEFORE_US * SAMPLES_US
        frames[label] = {
            "first_pair": first,
            "offset_us": (first - nominal) / SAMPLES_US,
            "before_nominal": _window(relative, nominal - before, nominal),
            "before_preamble": _window(relative, prior_end - before, prior_end),
            "nominal_to_guard": _window(relative, nominal, prior_end),
        }
    return {
        "model": model,
        "status": "measured"
        if stats["reference_power_counts2"] is not None
        else "no_reference",
        **stats,
        "background": _window(relative, 0, len(raw) // 2),
        "frames": frames,
    }


def _trial(folder, row, exchange, dual_ltf):
    record = _read(folder / "result.json")
    _require(fingerprint(record) == row["_record"], "RESULT_CHANGED")
    sent, _ = _sent(row, record["round"])
    decoded, _ = _locations(folder, row, exchange, dual_ltf)
    result = {"round_no": record["round"]["round_no"], "tx": {}, "receivers": []}
    if decoded is None or not sent:
        result["status"] = "no_bound_decode" if decoded is None else "no_bound_timing"
        return result
    _require(
        row["both_payloads"] and "PAYLOAD_NOT_CONFIRMED" not in row["errors"],
        "UNBOUND_IQ",
    )
    latency = row.get("tx_latency", {})
    profile = row["profile"]
    slots = dict(zip(LABELS, profile["schedule_us"], strict=True))
    failure = row["tx_failure"]
    result.update(
        status="failed_round" if exchange else "complete_decode",
        failure_stage=failure["stage"] if failure else None,
        failure_reason=failure["reason"] if failure else None,
    )
    for label, nominal in slots.items():
        if label not in sent:
            continue
        item = sent[label]
        delta = item["callback_delta_us"]
        api = (
            latency["events"].get(label, {}) if latency.get("status") == "bound" else {}
        )
        result["tx"][label] = {
            "nominal_us": nominal,
            "submitted_delta_us": item["submitted_delta_us"],
            "callback_delta_us": delta,
            "callback_status": item["callback_status"],
            "callback_over_limit": None
            if delta is None
            else delta > report._tx_limits(label)[1],
            "api_duration_us": api.get("api_duration_us"),
            "after_return_us": api.get("after_return_us"),
        }
    models = profile.get("rx_models", ["C5", "C5"])
    for mac, model, hits in zip(record["plan"]["rx"], models, decoded, strict=True):
        raw = _read_rx(record, folder, mac)
        result["receivers"].append(_receiver(raw, model, hits, slots, result["tx"]))
    _require(
        fingerprint(_read(folder / "result.json")) == row["_record"], "RESULT_CHANGED"
    )
    return result


def summarize(roots, *, partial=(), dual_ltf=False):
    """Recheck the original reservation, timing, IQ8, decode and round identity."""
    pending = {}
    for exchange in map(Path, partial):
        key = _read(exchange / "request.json")["source_sha256"]
        _require(key not in pending, "DUPLICATE_HANDOFF")
        pending[key] = exchange
    ids, rounds = set(), set()
    rows = []
    for folder in report._folders(roots):
        row = report.inspect(folder, dual_ltf=dual_ltf)
        if row is None:
            continue
        _require(
            row["profile"]
            and ("_round" in row or "NOT_STARTED" in row["errors"])
            and "MISSING_OR_INVALID_ROUND" not in row["errors"],
            "UNBOUND_ROUND",
        )
        _require(
            row["id"] not in ids and row.get("_round") not in rounds, "DUPLICATE_ROUND"
        )
        ids.add(row["id"])
        if "_round" in row:
            rounds.add(row["_round"])
        rows.append(_trial(folder, row, pending.pop(row["_record"], None), dual_ltf))
    _require(rows and not pending, "MISSING_ROUND")
    return {
        "scope": "receiver-local-activity-only",
        "limits": (
            "仅显示各接收窗内相对功率。接收增益、噪声和其他信号均可改变结果。"
            "不能据此判断发射端信道忙闲、退避或迟到原因，不能证明同步或改变验收结论。"
        ),
        "basis": (
            "发射延迟相对各自排程。接收端按本路样本对从零计，区间不含右端。"
            "每个完整时间格分别去除 I、Q 均值，功率为两分量方差之和。"
            "排除本轮已解帧及两侧保护区、触及量程边界或恒定的格，"
            "以本路余下格功率的第 10 百分位为基准。比例仅统计可用格。"
            "名义时隙至前导保护区之间没有正间隔时返回 null。"
        ),
        "pairs_per_us": SAMPLES_US,
        "bin_us": _BIN_US,
        "guard_us": _GUARD_US,
        "before_us": _BEFORE_US,
        "min_reference_bins": _MIN_REFERENCE,
        "threshold_db": ENERGY_DB,
        "rounds": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--partial", action="append", type=Path, default=[])
    parser.add_argument("--dual-ltf", action="store_true")
    try:
        result = summarize(**vars(parser.parse_args(argv)))
    except report.INVALID:
        parser.error("请核对独立解码、双路原件和轮次回执")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
