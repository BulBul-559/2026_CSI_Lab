"""Offline consistency check of individual retained C5 bridge run directories.

Only reads the fixed iq_anchor artifacts. No bindings, hardware access or writes.
Stored window masks are host observations, not independently authenticated RF
transcripts. No wireless recovery, shot identity or synchronization is certified.
"""

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from csi_lab.hardware import iq_air_window as window
from csi_lab.hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    _schedule,
    receiver_models,
    rx_delay,
)
from csi_lab.hardware.iq_blocks import Segment, encode
from csi_lab.signal.iq_events import LABELS
from csi_lab.signal.iq_receipt import verify_capture

from . import iq_air_read as air
from . import iq_events, iq_he, iq_tx_latency
from .iq_anchor import diagnostic_flags, fingerprint
from .iq_anchor_report import INVALID, _failed_tx
from .iq_report import _application, _transition
from .iq_retained import release_record

_FAILURES = {
    "PAYLOAD_NOT_CONFIRMED",
    "STOP_UNCONFIRMED",
    "AIR_CHECK_UNCONFIRMED",
    "RETENTION_NOT_CONFIRMED",
    "RELEASE_UNCONFIRMED",
}


def _need(condition):
    if not condition:
        raise ValueError


def _read(path):
    _need(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1)
    obj = iq_he._read(path)
    _need(isinstance(obj, dict))
    return obj


def _equal(left, right):
    # Ordinary Python equality silently treats True as 1 in nested evidence.
    _need(fingerprint(left) == fingerprint(right))


def _board(mac, info):
    board = {"mac": mac, "csi_elf": info["running_elf"], "iq_elf": info["other_elf"]}
    _need(
        _application(board, info, "csi")
        and board["csi_elf"] != board["iq_elf"]
        and all(re.fullmatch("[a-f0-9]{64}", board[k]) for k in ("csi_elf", "iq_elf"))
        and (info["last_op"] is None or re.fullmatch("[a-f0-9]{16}", info["last_op"]))
    )
    return board


def _reservation(initial, report):
    _need(
        set(initial)
        == {"plan", "before", "air_probe", "guard_epoch_sha256", "run_id", "restored"}
        and initial["restored"] is False
        and re.fullmatch("[a-f0-9]{32}", initial["run_id"])
    )
    iq_events._check_reservation(initial, report)
    _equal(initial, {**{k: report[k] for k in initial}, "restored": False})
    plan, binding = initial["plan"], initial["air_probe"]
    tx, leaf, via = plan["tx"], binding["leaf"], binding["via"]
    _need(
        receiver_models(plan) == ("C5",)
        and diagnostic_flags(plan).get("retained_bench")
        and "published" not in plan
        and plan["rx"] == [leaf]
        and len({tx, leaf, via}) == 3
        and all(re.fullmatch("[0-9a-f]{12}", mac) for mac in (tx, leaf, via))
        and set(initial["before"]) == {tx, leaf}
        and re.fullmatch("[0-9a-f]{32}", binding["group"])
        and binding["scope"] in (air.SAMPLE_SCOPE, air.WINDOW_SCOPE)
    )
    full = binding["scope"] == air.WINDOW_SCOPE
    _equal(binding["ttl_ms"], air.WINDOW_TTL_MS if full else air.TTL_MS)
    _board(via, binding["before"])
    _board(tx, initial["before"][tx])
    board = _board(leaf, initial["before"][leaf])
    slots = plan["schedule_us"]
    _equal(slots, _schedule([t for t in (slots[1], slots[3]) if t]))
    _equal(
        [plan["center_hz"], plan["delay_us"], plan["rate_hz"]],
        [2462000000, DELAY_US, RATE],
    )
    rx_delay(plan.get("rx_lead_us", 0))
    return board, full


def _transition_check(report, board, previous, step, target):
    leaf = board["mac"]
    _need(set(report[step]) == {leaf})
    action = report[step][leaf]
    _need(
        action.get("error") is None
        and action.get("cleanup_error") is None
        and action["target"]["bridge"] is False
        and action["target"]["alternative_path"] is False
        and type(action["commit_ack"]) is bool
        and type(action["confirmation_ack"]) is bool
    )
    _equal(action["original"], previous)
    return _transition(board, action, previous, target)


def _round(report, board, obs):
    plan, r = report["plan"], report["round"]
    leaf, tx = board["mac"], plan["tx"]
    _need(
        r["members"] == {leaf: obs["boot"], tx: report["before"][tx]["boot"]}
        and set(r["receivers"]) == {leaf}
        and r["run_id"] == report["run_id"]
        and r["plan_hash"] == fingerprint(plan)
        and type(r["round_no"]) is int
        and 0 < r["round_no"] < 2**31
        and re.fullmatch("[a-f0-9]{64}", r["token_sha256"])
        and r["sent"] is True
        and r["same_event_verified"] is False
        and r["aligned"] is False
    )


def _timing(report):
    # iq_events._schedule_check requires two actual receivers. Verify this
    # single-receiver profile directly, without manufacturing another member.
    plan, r = report["plan"], report["round"]
    events = [
        ("R", 0),
        *(
            (k, DELAY_US + t)
            for k, t in zip(LABELS, plan["schedule_us"], strict=True)
            if t
        ),
    ]
    count = len(events)
    _need(
        r["tx_status"] == f"@ISTAT {r['round_no']} done {count} {count} {count} - home"
        and "failed_times" not in r
        and "error" not in r
        and "stop_unconfirmed" not in r
    )
    for i, ((label, target), item) in enumerate(zip(events, r["times"], strict=True)):
        start, end = item["submitted_us"], item["callback_us"]
        _need(
            type(start) is int
            and type(end) is int
            and target <= start <= target + (200 if i else 0)
            and start <= end <= target + (500 if i else 4000)
        )
        _equal(
            item,
            {
                "kind": label[0],
                "slot": int(label[1]) if label.startswith("D") else 0,
                "seq": i,
                "scheduled_us": target,
                "submitted_us": start,
                "callback_us": end,
            },
        )
    latency = iq_tx_latency.observations(r, plan["schedule_us"], verified=True)
    if plan.get("tx_latency"):
        _need(
            latency["status"] == "bound"
            or latency["status"] == "missing"
            and r.get("tx_latency_error") == "ILAT_READ_FAILED"
        )
    else:
        _need("tx_latency" not in r and "tx_latency_error" not in r)
    return {
        "reference_callback_us": r["times"][0]["callback_us"],
        "max_submit_delta_us": max(
            x["submitted_us"] - x["scheduled_us"] for x in r["times"][1:]
        ),
        "max_callback_delta_us": max(
            x["callback_us"] - x["scheduled_us"] for x in r["times"][1:]
        ),
        "latency": latency["status"],
    }


def _payload(folder, report, mac):
    item = report["round"]["receivers"][mac]
    path = folder / (mac + ".iq8")
    _need(
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_nlink == 1
        and not (folder / (mac + ".partial")).exists()
        and all(
            type(item[k]) is int
            for k in (
                "rx_ctrl_us",
                "callback_us",
                "proxy_us",
                "proxy_delay_us",
                "bytes",
            )
        )
        and item["proxy_calibrated"] is False
        and not {"raw", "error", "storage_error"}.intersection(item)
        and item.get("model", "C5") == "C5"
        and report["storage_confirmed"] is True
    )
    raw = iq_events._read_rx(report, folder, mac, require_release=False)
    evidence = verify_capture(raw, item["receipt"], PAIRS, RATE)
    _equal({k: item[k] for k in evidence}, evidence)
    return raw, evidence


def _windows(segment, result, *, remote_read_seconds=None):
    return window.audit_windows(
        segment,
        result,
        limit_ms=remote_read_seconds * 1000
        if remote_read_seconds is not None
        else air.WINDOW_TTL_MS,
        retry_noend=remote_read_seconds is not None,
    )


def _segment(report, proof, full):
    r, binding = report["round"], report["air_probe"]
    return Segment(
        session=fingerprint(binding),
        run=report["run_id"],
        round_id=str(r["round_no"]),
        item=r["plan_hash"],
        segment=proof["crc32"],
        device=binding["leaf"],
        boot=proof["boot"],
        generation=1,
        size=proof["bytes"],
        payload=window.PAYLOAD if full else air.PAYLOAD,
    )


def _air_failure(folder, report, proof, full):
    """Distinguish a safely deferred, failed attempt from contradictory evidence.

    Failure can interrupt a reply at any byte. The final 'valid' bitmap may
    be just a prefix. Never infer damage, a complete transfer or release.
    """
    _need(
        report["recovery_deferred"] is True
        and report["restored"] is False
        and "after" not in report
        and "recovery" not in report
        and not (folder / "before-release.json").exists()
    )
    _equal(report["retention"], {report["air_probe"]["leaf"]: proof})
    if "air_result" not in report:
        return {"stage": "before_link", "closed": None}
    result = report["air_result"]
    stage = result.get("stage", "before_link")
    _need(
        stage
        in (
            "before_link",
            "open",
            "hold_before",
            "range_checks",
            "windows" if full else "samples",
            "hold_after",
            "close",
            "verify",
        )
        and result["verified"] is False
        and result["full_transfer"] is False
        and result["segment_tag"] == _segment(report, proof, full).tag.hex()
        and type(result["closed"]) is bool
        and (stage != "verify" or result["closed"])
        and (stage != "close" or not result["closed"])
    )
    if stage == "before_link":
        _need("link_elapsed_ms" not in result and not result["closed"])
    else:
        elapsed = result["link_elapsed_ms"]
        _need(type(elapsed) in (float, int) and math.isfinite(elapsed) and elapsed >= 0)
    return {
        "stage": stage,
        "closed": result["closed"] if stage != "before_link" else None,
    }


def _transfer(folder, report, raw, proof, full):
    result, binding = report["air_result"], report["air_probe"]
    segment = _segment(report, proof, full)
    _need(
        result["segment_tag"] == segment.tag.hex()
        and result["verified"] is True
        and result["closed"] is True
        and result["full_transfer"] is full
        and result["stage"] == "done"
        and type(result["link_elapsed_ms"]) in (float, int)
        and 0 < result["link_elapsed_ms"] < binding["ttl_ms"]
    )
    path = folder / "wireless.iq8"
    if full:
        _need(
            result["file"] == path.name
            and result["duration_ms"] <= result["link_elapsed_ms"]
            and path.is_file()
            and not path.is_symlink()
            and path.stat().st_nlink == 1
            and path.stat().st_size == len(raw)
            and result["sha256"] == proof["sha256"]
            and path.read_bytes() == raw
        )
        return _windows(segment, result)
    _need(not path.exists() and not path.is_symlink())
    blocks = []
    for number in (0, segment.count // 2, segment.count - 1):
        start = number * segment.payload
        data = raw[start : start + segment.length(start)]
        frame = encode(segment, start, data)
        blocks.append(
            {
                "index": number,
                "offset": start,
                "bytes": len(data),
                "frame_sha256": hashlib.sha256(frame).hexdigest(),
            }
        )
    _equal(
        result,
        {
            "verified": True,
            "closed": True,
            "full_transfer": False,
            "segment_tag": segment.tag.hex(),
            "blocks": blocks,
            "stage": "done",
            "link_elapsed_ms": result["link_elapsed_ms"],
        },
    )
    return {
        "sampled_blocks": len(blocks),
        "sampled_bytes": sum(b["bytes"] for b in blocks),
    }


def inspect(folder, *, require_full=False):
    """Return only bounded measurements and fixed labels, including for failures."""
    folder = Path(folder)
    row = {
        "passed": False,
        "verdict": "rejected",
        "scope": None,
        "full_transfer": False,
        "trigger_verified": False,
        "wired_verified": False,
        "released": False,
        "restored": False,
        "same_event_verified": False,
        "sample_sync_verified": False,
    }
    stage = "RESERVATION"
    try:
        _need(folder.is_dir() and not folder.is_symlink())
        initial = _read(folder / "reservation.json")
        stage = "RESULT"
        report = _read(folder / "result.json")
        stage = "RESERVATION_BINDING"
        board, full = _reservation(initial, report)
        row["scope"] = "window" if full else "three_blocks"
        mac = board["mac"]
        if "error" in report:
            error = report["error"]
            row["reported_error"] = error if error in _FAILURES else "UNKNOWN"
        row["recovery_deferred"] = report.get("recovery_deferred") is True
        stage = "SWITCH"
        obs = _transition_check(report, board, report["before"][mac], "switch", "iq")
        stage = "ROUND"
        _round(report, board, obs)
        r = report["round"]
        stage = "TX_TIMING"
        failure = _failed_tx(r, report["plan"])
        if failure:
            row["tx_failure"] = {k: failure[k] for k in ("reason", "stage", "evidence")}
            _need(
                failure["evidence"] == "bound"
                and "error" in r
                and "stop_unconfirmed" not in r
            )
            if "tx_latency" in r:
                _need(
                    report["plan"].get("tx_latency")
                    and iq_tx_latency.observations(
                        r,
                        report["plan"]["schedule_us"],
                        verified=False,
                        failure=failure,
                    )["status"]
                    == "bound"
                )
        else:
            row["timing"] = _timing(report)
        stage = "WIRED_PAYLOAD"
        raw, evidence = _payload(folder, report, mac)
        row["wired_verified"] = True
        row["rx_proxy_delay_us"] = r["receivers"][mac]["proxy_delay_us"]
        stage = "TRIGGER"
        if failure:
            _need(r["trigger_verified"] is False and "air_result" not in report)
        else:
            _need(r["trigger_verified"] is True)
            row["trigger_verified"] = True
        proof = release_record(
            obs["boot"], r["round_no"], raw, evidence, released=False
        )
        if not failure:
            if report.get("error") == "AIR_CHECK_UNCONFIRMED":
                stage = "AIR_FAILURE_EVIDENCE"
                row["air_failure"] = _air_failure(folder, report, proof, full)
                row["error"] = "AIR_TRANSFER"
                return row
            stage = "AIR_TRANSFER"
            row["transfer"] = _transfer(folder, report, raw, proof, full)
            row["link_elapsed_ms"] = report["air_result"]["link_elapsed_ms"]
            row["closed"] = True
        stage = "BEFORE_RELEASE"
        held = _read(folder / "before-release.json")
        expected = {
            k: v for k, v in report.items() if k not in ("after", "recovery", "error")
        }
        expected.update(recovery_deferred=True, restored=False, retention={mac: proof})
        _equal(held, expected)
        if report.get("error") == "RELEASE_UNCONFIRMED":
            stage = "RELEASE_FAILURE_EVIDENCE"
            _equal(report["retention"], held["retention"])
            _need(
                report["restored"] is False
                and report["recovery_deferred"] is True
                and "recovery" not in report
                and "after" not in report
            )
            row["error"] = "RELEASE"
            return row
        stage = "RELEASE"
        _need("recovery_deferred" not in report and "error" not in report)
        _equal(report["retention"], {mac: {**proof, "released": True}})
        row["released"] = True
        stage = "RESTORE"
        after = _transition_check(report, board, obs, "recovery", "csi")
        _equal(report["after"], {**report["before"], mac: after})
        _need(
            report["restored"] is True
            and after["boot"] != report["before"][mac]["boot"]
            and after["last_op"] != obs["last_op"]
        )
        row["restored"] = True
        stage = "TX_FAILED"
        _need(not failure)
        stage = "REQUIRE_FULL"
        _need(full or not require_full)
        row.update(
            passed=True,
            verdict="window_verified" if full else "sample_only",
            full_transfer=full,
        )
    except INVALID:
        row["error"] = stage
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directories", nargs="+", type=Path)
    parser.add_argument("--require-full", action="store_true", help="仅整窗回读可通过")
    args = parser.parse_args(argv)
    rows = [
        inspect(folder, require_full=args.require_full) for folder in args.directories
    ]
    print(json.dumps({"results": rows}, allow_nan=False, indent=2))
    return int(any(not row["passed"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
