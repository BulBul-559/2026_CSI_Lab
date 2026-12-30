"""Offline T13 comparison. Repeat --trial NAME=DIR for S31 stream-bench trials.

Read only the named local trial directories, never the live network, board,
bindings or manifest. A valid report can describe a failed or incomplete run.
"""

import argparse
import json
import re
import stat
from collections import Counter
from dataclasses import asdict, fields
from pathlib import Path

from csi_lab.hardware.iq_mode import ModeError, ModeInfo, ModeResult, ModeTarget
from csi_lab.hardware.iq_stream import CENTER, PAIRS, RATE
from csi_lab.hardware.iq_stream_bench import check_options

from .iq_report import _application, _transition
from .iq_stream_load import audit

PROTOCOL = "S31-ESR2-UART/1"
PER_US = RATE // 1_000_000
ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OverflowError,
    RecursionError,
    RuntimeError,
)
FAULTS = {"control", "udp", "device", "archive", "stop", "shutdown", "drain"}
# Status values, never arbitrary error messages, adapter names or identifiers.
MODE_FAILURES = {"isolated", "rejected", "aborted", "blocked", "rolled_back", "failed"}


def _check(ok):
    if not ok:
        raise ValueError("ESR2 实验原件不一致")


def _local(path, *, directory=False, limit=1 << 20):
    _check(not str(path).startswith(("//", "\\\\")))
    s = path.lstat()
    _check(
        not (getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )
    _check(
        stat.S_ISDIR(s.st_mode)
        if directory
        else stat.S_ISREG(s.st_mode) and s.st_size <= limit
    )
    return s.st_size, s.st_mtime_ns, s.st_ino


def _unique(items):
    value = dict(items)
    _check(len(value) == len(items))
    return value


def _read(path):
    _local(path)
    value = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    _check(isinstance(value, dict))
    json.dumps(value, allow_nan=False)
    return value


def _same(a, b):
    # Python's == alone would accept true in place of a count of one.
    _check(json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True))


def _plan(record, reservation):
    plan = record["plan"]
    initial = record["before"]
    _same(
        reservation,
        {
            "before": initial,
            "plan": plan,
            "success": False,
            "restored": False,
            "sync": "unknown",
            "silence_verified": False,
            "order_verified": False,
        },
    )
    _check(
        plan["model"] == "S31"
        and plan["profile"] == "s31-esr2-bench"
        and plan["stream_bench"] is True
        and plan["sync_bench"] is False
        and plan["rate_hz"] == RATE
        and plan["center_hz"] == CENTER
        and all(re.fullmatch("[a-f0-9]{64}", plan[x]) for x in ("iq_elf", "csi_elf"))
        and plan["iq_elf"] != plan["csi_elf"]
        and re.fullmatch("[a-f0-9]{12}", plan["mac"])
        and plan["mac"] != plan["nic_mac"]
        and _application(plan, initial, "csi")
        and record["sync"] == "unknown"
        and record["silence_verified"] is False
        and record["order_verified"] is False
    )
    target = check_options(plan["nic_mac"], plan["seconds"], plan["order"])
    _same(target, plan["sample_count"])
    return plan


def _blocked(step, iq, plan):
    """A failed restore preflight has no PREP, commit or confirmation."""
    target = ModeTarget(plan["mac"], iq["boot"], "csi", plan["csi_elf"], plan["iq_elf"])
    probe, reason = step["original"], step["error"]
    _check(isinstance(reason, str))
    info = None
    if probe is None:
        # No matching, parseable MINFO arrived. Never fill in the last known
        # IQ identity or expose an arbitrary device error in the report.
        _check(
            reason
            in {
                "NOT_AUTHORIZED",
                "MODE_PATH_LOST",
                "MODE_TIMEOUT",
                "MODE_PROTOCOL",
                "MODE_UNSUPPORTED",
                "MODE_WRONG_BOARD",
            }
        )
    else:
        # Apply the wire grammar and the same failure precedence as
        # ModeTransaction._preflight, without starting a mode transaction.
        _check(
            isinstance(probe, dict)
            and set(probe) == {field.name for field in fields(ModeInfo)}
        )
        line = (
            f"@MODE 1 {probe['mac']} {probe['boot']} {probe['running']} "
            f"{probe['running_elf']} {probe['other_elf'] or '-'} {probe['state']} "
            f"{int(bool(probe['idle']))} {probe['last_op'] or '-'}\n"
        )
        try:
            info = ModeInfo.parse(line.encode("ascii"))
        except ModeError as exc:
            raise ValueError("ESR2 回程预检身份无效") from exc
        _check(info.mac == target.mac and info.last_op != step["op"])
        if info.boot != target.boot:
            _check(reason == "MODE_BOOT_CHANGED")
        elif not info.idle or info.state != "valid":
            _check(reason == "MODE_NOT_READY")
        else:
            _check(
                reason == "MODE_IMAGE_MISMATCH"
                and (
                    info.running_elf != target.elf(info.running)
                    or (
                        info.running != target.target
                        and info.other_elf != target.csi_elf
                    )
                )
            )
    # An initial read sets original and observed together. No ACK or cleanup
    # can exist on this path, including when the probe never got a response.
    expected = ModeResult(
        target, step["op"], status="blocked", original=info, observed=info, error=reason
    )
    _same(step, asdict(expected))


def _recovery(record, iq):
    plan, step = record["plan"], record["recovery"]
    _check(
        step["target"]["target"] == "csi"
        and step["target"]["boot"] == iq["boot"]
        and all(step["target"][k] == plan[k] for k in ("mac", "iq_elf", "csi_elf"))
        and re.fullmatch("[a-f0-9]{16}", step["op"])
        and iq["last_op"] != step["op"]
    )
    if step["status"] == "blocked":
        _blocked(step, iq, plan)
    else:
        _same(iq, step["original"])
    if step["status"] == "confirmed":
        after = _transition(plan, step, iq, "csi")
        _check(step["error"] is None and step["cleanup_error"] is None)
        if record["restored"] is True:
            _same(after, record["after"])
            _check(
                after["boot"] != record["before"]["boot"]
                and "error" not in record
                and record["success"] is record["stream"]["complete"]
            )
            return "confirmed"
    else:
        _check(
            step["status"] in MODE_FAILURES
            and "after" not in record
            and record["error"] == (step["error"] or step["status"])
        )
    _check(
        record["restored"] is False and record["success"] is False and record["error"]
    )
    return "unconfirmed" if step["status"] == "confirmed" else step["status"]


def _nic(directory, epoch):
    path = directory / "nic.json"
    try:
        unavailable = _read(directory / "nic-unavailable.json")
    except FileNotFoundError:
        reason = None
    else:
        reason = unavailable.get("reason")
        _check(reason in ("adapter_changed", "counter_decreased"))
        _same(unavailable, {"run_epoch": epoch, "reason": reason})
    try:
        stats = _read(path)
    except FileNotFoundError:
        return {}, reason
    _check(reason is None)
    _check(
        set(stats) == {"run_epoch", "same_adapter", "before", "after"}
        and stats["same_adapter"] is True
        and type(stats["run_epoch"]) is int
        and stats["run_epoch"] == epoch
        and all(
            type(stats[k]) is list and len(stats[k]) == 3 for k in ("before", "after")
        )
    )
    # audit() validates all six uint64 counters, including monotonically increasing pairs.
    return {"nic_before": stats["before"], "nic_after": stats["after"]}, None


def _positions(path, target, end_known):
    # SpoolReader validates continuity, clock and offsets. Additionally check
    # this firmware's packet grid and retain the tail beyond the detail cap.
    last, final, maximum, first, tail = None, 0, 0, 0, 0
    gap_start = gap_end = None
    counts = Counter()
    starts_mod3 = [0, 0, 0]
    intervals = Counter()
    previous_start = None
    with path.open("rb") as lines:
        for line in lines:
            item = json.loads(line, object_pairs_hook=_unique)
            final = item["end_exclusive"]
            _check(final <= target and final % PAIRS == 0)
            if item["kind"] == "segment":
                last = final
            else:
                start = item["first_missing"]
                # One 4032-byte S31 group carries three 1344-byte payloads.
                # Count absolute, zero-based packet positions across all lines.
                _check(start % PAIRS == 0)
                packet = start // PAIRS
                starts_mod3[packet % 3] += 1
                if previous_start is not None:
                    intervals[packet - previous_start] += 1
                previous_start = packet
                if gap_start is None:
                    gap_start = start
                gap_end = final
                counts[(final - start) // PAIRS] += 1
                maximum = max(maximum, final - start)
                if start == 0:
                    first = final
                if end_known and final == target:
                    tail = target - start
    # Non-OK END does not establish the terminal sample index. A final gap
    # without either the next received packet or a known end is unsupported.
    _check(end_known or final == (last or 0))
    return {
        "last_received_end": last,
        "tail_received": (last == target) if end_known else None,
        "largest_gap_us": maximum / PER_US,
        "first_gap_us": gap_start / PER_US if gap_start is not None else None,
        "last_gap_end_us": gap_end / PER_US if gap_end is not None else None,
        "common_gap_sizes": [
            {"packets": width, "occurrences": amount}
            for width, amount in counts.most_common(5)
        ],
        "gap_start_mod3_counts": starts_mod3,
        "common_gap_start_intervals": [
            {"packets": delta, "occurrences": amount}
            for delta, amount in intervals.most_common(5)
        ],
        "leading_gap_us": first / PER_US if last is not None else None,
        "trailing_gap_us": tail / PER_US if end_known and last is not None else None,
    }


def _host_diagnostics(ev, src):
    """Cross-check the optional worker snapshot as a unit, including failed runs."""
    host, faults = ev["host"], ev["faults"]
    if "stop_requested" in ev:
        # STSTOP and the board END are independent. A normal END is unsolicited.
        _check(ev["stop_requested"] is ("stop" in faults))

    keys = (
        "start_to_first_us",
        "received_at_end",
        "received_after_end",
        "drain_idle_us",
        "drain_complete",
        "reorder_pending_before_finish",
        "reorder_abandoned_packets",
    )
    if not any(k in host for k in keys):
        return dict.fromkeys(keys)  # Pre-diagnostics workers never measured these.
    _check(all(k in host for k in keys))
    for key in keys:
        n = host[key]
        if key != "drain_complete" and n is not None:
            _check(type(n) is int and 0 <= n < 2**64)
    received = host["received_packets"]
    # The worker is started before STSTART. An earlier datagram has no latency.
    _check(host["start_to_first_us"] is None or received > 0)
    at_end, after = host["received_at_end"], host["received_after_end"]
    idle, drained = host["drain_idle_us"], host["drain_complete"]
    if ev["stop_confirmed"]:
        _check(at_end is not None and after is not None and at_end + after == received)
        pipe_fault = bool({"udp", "archive", "shutdown", "drain"}.intersection(faults))
        _check(drained is (idle is not None and not pipe_fault))
        _check(drained or pipe_fault or "control" in faults)
    else:
        _check(all(x is None for x in (at_end, after, idle, drained)))

    # At close() the writer has joined, but finish() has not yet flushed the
    # bounded reorder queue. Only a writer error prevents its normal commit.
    pending, abandoned = (
        host["reorder_pending_before_finish"],
        host["reorder_abandoned_packets"],
    )
    _check(pending is not None and pending <= min(64, host["enqueued_packets"]))
    _check(abandoned == (pending if "archive" in faults else 0))
    # A throwing feed() can enqueue one more segment before the worker increments
    # processed_packets. No other queued datagram has reached the writer.
    _check(
        src["stored_packets"] + abandoned
        <= min(
            host["enqueued_packets"],
            host["processed_packets"] + int("archive" in faults),
        )
    )
    if "archive" not in faults:
        _check(pending <= src["stored_packets"])
    return {k: host[k] for k in keys}


def _stream(directory, plan, iq):
    path = directory / "stream"
    _local(path, directory=True)
    target = plan["sample_count"]
    limits = {
        "status.json": 1 << 20,
        "index.jsonl": 128 << 20,
        "samples.iq8": 2 * target,
    }

    def stamp():
        return [_local(path / k, limit=n) for k, n in limits.items()]

    before = stamp()
    status = _read(path / "status.json")
    ev = status["evidence"]
    _same(ev["device"], iq)
    _same(ev["seconds"], plan["seconds"])
    _same(ev["target"], target)
    _check(
        ev["protocol"] == PROTOCOL
        and status["order"] == plan["order"]
        and ev.get("simulated", False) is False
        and type(ev["stop_confirmed"]) is bool
        and isinstance(ev["host"], dict)
        and (
            "schema" in ev["host"]
            or set(ev["host"]) == {"foreign_packets", "host_overflows"}
        )
        and isinstance(ev["faults"], dict)
        and set(ev["faults"]) <= FAULTS
    )
    counters, unavailable = _nic(directory, status["epoch"])
    src = audit(path, **counters)
    positions = _positions(path / "index.jsonl", target, src["end_known"])
    _check(stamp() == before and (not ev["faults"] or src["failed"]))
    _same(status["recorded_seconds"], src["recorded_pairs"] / RATE)
    _same(status["longest_seconds"], status["longest_pairs"] / RATE)
    board = src["board"]
    terminal = ev.get("terminal")
    sent = produced = None
    if board is not None:
        produced, sent = board["produced"], board["sent"]
        _check(
            set(terminal) == {"status", "produced", "sent", "elapsed_us", "backlog"}
            and produced <= target
            and type(terminal["elapsed_us"]) is int
            and 0 <= terminal["elapsed_us"] < 10**8
            and type(terminal["backlog"]) is int
            and 0 <= terminal["backlog"] < 10**6
        )
        if board["status"] == "OK":
            _check(
                produced == target
                and terminal["backlog"] < 7
                and abs(terminal["elapsed_us"] - target // PER_US) <= 100000
                and "device" not in ev["faults"]
            )
        else:
            _check(
                src["failed"]
                and ev["faults"].get("device") == "板端停止 · " + board["status"]
            )
    else:
        _check(not ev["stop_confirmed"] and not src["end_known"] and src["failed"])
    host = src["host"]
    received = host.get("received_packets")
    stored = src["stored_packets"]
    _check(received is None or stored <= host["processed_packets"])
    _check(not host["host_overflows"] or src["failed"])
    for gap in src["gap_details"]:
        gap["position"] = (
            "whole"
            if not stored
            else "prefix"
            if gap["first_pair"] == 0
            else "suffix"
            if gap["end_pair"] == target and src["end_known"]
            else "internal"
        )
    return status, {
        "protocol": ev["protocol"],
        "schema": status["schema"],
        "stop_requested": ev.get("stop_requested"),
        "stop_confirmed": ev["stop_confirmed"],
        "board": terminal,
        "fault_stages": sorted(ev["faults"]),
        "spool_failed": src["failed"],
        "host": {
            "schema": ev["host"].get("schema"),
            **host,
            **_host_diagnostics(ev, src),
        },
        "nic": src["nic"],
        "nic_unavailable": unavailable,
        "packet_counts": {
            "target": target // PAIRS,
            "stored": stored,
            "not_produced": (target - produced) // PAIRS if board else None,
            "produced_not_submitted": produced // PAIRS - sent if board else None,
            "submitted_minus_stored": sent - stored if board else None,
            "submitted_minus_received": sent - received
            if board and received is not None
            else None,
        },
        "timeline": {
            **{
                k: src[k]
                for k in (
                    "complete",
                    "start_known",
                    "end_known",
                    "recorded_pairs",
                    "missing_pairs",
                    "gaps",
                    "gap_details",
                    "omitted_gaps",
                    "duplicates",
                    "late",
                    "reordered",
                    "malformed",
                    "other_epoch",
                )
            },
            **positions,
            "first_received": status["first_sample"],
            "recorded_us": src["recorded_pairs"] / PER_US,
            "missing_us": src["missing_pairs"] / PER_US,
            "longest_contiguous_us": status["longest_pairs"] / PER_US,
        },
    }


def summarize(directory):
    """Read the original trial evidence. Do not equate a complete spool with restored CSI."""
    directory = Path(directory)
    _local(directory, directory=True)
    reservation = _read(directory / "reservation.json")
    result = _read(directory / "result.json")
    plan = _plan(result, reservation)
    base = {
        "iq_elf_sha256": plan["iq_elf"],
        "csi_elf_sha256": plan["csi_elf"],
        "seconds": plan["seconds"],
        "order": plan["order"],
        "target_pairs": plan["sample_count"],
        "rate_hz": RATE,
    }
    _same(result["before"], result["switch"]["original"])
    iq = _transition(plan, result["switch"], result["before"], "iq")
    _check(
        result["switch"]["error"] is None and result["switch"]["cleanup_error"] is None
    )
    if result.get("stream", {}).get("started") is False:
        _check(
            result["stream"]["complete"] is False
            and set(result["stream"]) == {"complete", "started", "error"}
            and not (directory / "stream").exists()
            and not (directory / "nic.json").exists()
            and not (directory / "nic-unavailable.json").exists()
        )
        payload = {"stage": "not_started"}
    else:
        status, payload = _stream(directory, plan, iq)
        payload["stage"] = "spooled"
        if "stream" not in result:
            # A missing END, post-drain query failure or interrupted call
            # can leave a verifiable spool but no permission to switch back.
            _check(
                result["restored"] is False
                and result["success"] is False
                and result["error"]
                and "recovery" not in result
                and "after" not in result
                and not (directory / "before-recovery.json").exists()
            )
            return {**base, **payload, "recovery": "not_attempted"}
        _check(payload["stop_confirmed"])
        _same(
            result["stream"],
            {
                "sha256": status["sha256"],
                "gaps": status["gaps"],
                "complete": status["complete"],
                "end_known": status["end_known"],
                "terminal": status["evidence"]["terminal"],
            },
        )
    _same(
        _read(directory / "before-recovery.json"),
        {**reservation, "switch": result["switch"], "stream": result["stream"]},
    )
    return {**base, **payload, "recovery": _recovery(result, iq)}


def report(trials):
    rows = {}
    for name, directory in trials:
        _check(
            re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]{0,31}", name)
            and not re.fullmatch("[a-fA-F0-9]{12}", name.replace("-", ""))
            and name not in rows
        )
        rows[name] = summarize(directory)
    _check(rows)
    return {
        "schema": "esr2-trials/1",
        "scope": "S31 ESR2 离线回执交叉核对，不认证来源、标定或连续实采资格。",
        "limits": (
            "sent 只统计板端以太网驱动接受的包。计数差不能定位丢包原因。"
            "网卡差值可能包含其他流量。未知尾部不计缺口。"
            "gap_start_mod3_counts 依次为缺口首包零基编号除以 3 余 0、1、2 的次数。"
            "common_gap_start_intervals 为相邻缺口起点的包数间距前五项，区别于缺口宽度。"
            "首包耗时和 END 前后计数以主机观察为准，排空完成仍可能存在缺口。"
            "时刻以首个计划样本为零，区间右端不含。null 表示缺少证据。"
        ),
        "pairs_per_packet": PAIRS,
        "trials": rows,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--trial", required=True, action="append", metavar="NAME=DIR")
    args = cli.parse_args(argv)
    try:
        result = report(item.split("=", 1) for item in args.trial)
    except ERRORS:
        cli.error("标签或 ESR2 回执不完整、不一致，请核对本机离线原件")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
