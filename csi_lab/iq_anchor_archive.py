"""Hub archive for one CH11 reference and two independently recorded snapshots.

An on-time sender receipt and two complete windows do not identify an MPDU.
The immutable raw objects survive missed triggers, failed recovery and restarts.
"""

import hashlib
import io
import math
import re
from uuid import UUID

from . import iq_archive as archive
from . import objects
from .hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    check_window,
    receiver_models,
    rx_delay,
)
from .hardware.iq_first import observation
from .hardware.iq_tx_latency import observations
from .http import Problem, require
from .iq_schedule import BenchDocument
from .signal.iq import snapshot_quality
from .signal.iq_events import LABELS
from .signal.iq_h5 import write_package
from .signal.iq_receipt import verify_capture
from .store import digest, encode, now, uid

_BAD = (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)
_FALSE = {
    "same_event_verified": False,
    "aligned": False,
    "relative_fit_supported": False,
    "sample_sync_verified": False,
    "absolute_time_verified": False,
}
_STEP = ("kind", "slot", "seq", "scheduled_us", "submitted_us", "callback_us")
_LANE = ("mac", "model", "role", "device_id", "device_version", "item_id", "order")
_RX = (
    "anchor",
    "verified",
    "receipt",
    "bytes",
    "payload_sha256",
    "rx_ctrl_us",
    "callback_us",
    "proxy_us",
    "proxy_delay_us",
    "proxy_calibrated",
    "board",
    "crc32",
    "sha256",
    "sample_count",
    "rate_hz",
    "missing",
    "check",
    "signature",
    "status",
    "nodes",
    "backlog",
    "elapsed_us",
    "clock_pairs",
)


def _check(condition):
    if not condition:
        raise ValueError("IQ 双收回执、计划或原件不一致")


def _hex(value, n):
    return isinstance(value, str) and bool(re.fullmatch(rf"[0-9a-f]{{{n}}}", value))


def _attempt(fn, *args):
    try:
        return fn(*args)
    except _BAD:
        return False


def _select(value, keys):
    return {k: value[k] for k in keys if k in value}


def _plan(run):
    from .iq_capture_anchor import QUIET, quiet_plan

    snap = run["snapshot"]
    pre = snap["preflight"]
    doc = BenchDocument.model_validate(snap["bench"])
    station = doc.station
    plan = quiet_plan(doc)
    before = pre["initial"]["before"]
    lanes = snap["lanes"]
    _check(
        pre["readout"] == "anchor"
        and run["rounds"] == 1
        and run["plan_hash"] == station.plan_hash
        and run["plan_version_id"] == station.plan_version_id
        and run["station_id"] == station.station_id
        and encode(pre["initial"]["plan"]) == encode(plan)
        and len(lanes) == 2
        and lanes[0]["item_id"] == run["item_id"]
        and lanes[0]["device_id"] == run["device_id"]
        and len({v["item_id"] for v in lanes})
        == len({v["device_id"] for v in lanes})
        == 2
    )
    models = receiver_models(plan)
    for lane, rx, model in zip(lanes, station.rx, models, strict=True):
        _check(
            lane["mac"] == rx.mac
            and lane["role"] == rx.role
            and lane["model"] == model
            and lane["order"] == "QI"
        )
    endpoints = {
        plan["tx"]: plan.get("tx_model", "S31"),
        **dict(zip(plan["rx"], models, strict=True)),
    }
    _check(set(before) == set(endpoints))
    for mac, model in endpoints.items():
        original = before[mac]
        _check(
            original["mac"] == mac
            and original["running"] == "csi"
            and original["idle"] is True
            and original["state"] == "valid"
            and _hex(original["boot"], 16)
            and (original["running_elf"], original["other_elf"])
            == tuple(QUIET[model][:2])
        )
    return plan


def _same(run, report):
    initial = run["snapshot"]["preflight"]["initial"]
    return (
        report["run_id"] == run["run_id"]
        and report["next_round"] == initial["next_round"]
        and encode(report["plan"]) == encode(initial["plan"])
        and encode(report["before"]) == encode(initial["before"])
    )


def _transition(previous, step, app):
    """A fresh, confirmed MINFO is required even if a UART ACK went missing."""
    target, observed = step["target"], step["observed"]
    csi, iq = previous["running_elf"], previous["other_elf"]
    if app == "csi":
        csi, iq = iq, csi
    _check(
        step["status"] == "confirmed"
        and not step.get("error")
        and not step.get("cleanup_error")
        and step["original"] == previous
        and previous["running"] != app
        and target["mac"] == previous["mac"] == observed["mac"]
        and target["target"] == app
        and target["boot"] == previous["boot"]
        and (target["csi_elf"], target["iq_elf"]) == (csi, iq)
        and _hex(step["op"], 16)
        and observed["last_op"] == step["op"]
        and _hex(observed["boot"], 16)
        and observed["boot"] != previous["boot"]
        and observed["running"] == app
        and observed["state"] == "valid"
        and observed["idle"] is True
        and observed["running_elf"] == previous["other_elf"]
        and observed["other_elf"] == previous["running_elf"]
    )
    return observed


def _switched(run, report):
    plan = _plan(run)
    _check(_same(run, report) and set(report["switch"]) == set(plan["rx"]))
    return {
        mac: _transition(report["before"][mac], report["switch"][mac], "iq")
        for mac in plan["rx"]
    }


def _returned(run, report):
    iq = _switched(run, report)
    tx = report["plan"]["tx"]
    _check(
        report["restored"] is True
        and not report.get("recovery_deferred")
        and set(report["recovery"]) == set(iq)
        and set(report["after"]) == set(report["before"])
        and report["after"][tx] == report["before"][tx]
    )
    for mac, previous in iq.items():
        current = _transition(previous, report["recovery"][mac], "csi")
        _check(
            report["after"][mac] == current
            and current["boot"] != report["before"][mac]["boot"]
            and current["last_op"] != previous["last_op"]
        )
    return True


def _round(report):
    # Project only diagnostics needed by the archive. Never persist a raw
    # reservation token, transport object, filename or arbitrary error text.
    r = report.get("round") or {}
    result = _select(
        r,
        (
            "round_no",
            "run_id",
            "plan_hash",
            "token_sha256",
            "members",
            "sent",
            "trigger_verified",
            "same_event_verified",
            "aligned",
            "tx_status",
            "stop_unconfirmed",
        ),
    )
    if "tx_status" in result and not re.fullmatch(
        r"@ISTAT [0-9]{1,10} [a-z]{1,12} [0-6] [0-6] [0-6] [A-Z_-]{1,24} (?:held|home|isolated)",
        result["tx_status"],
    ):
        result.pop("tx_status")
        result["failed"] = True
    result["times"] = [_select(x, _STEP) for x in r.get("times", [])[:6]]
    if "failed_times" in r:
        result["failed_times"] = [
            line
            for line in r["failed_times"][:6]
            if re.fullmatch(r"@ITIME [0-9 RADVB-]{1,128}", line)
        ]
        result["failed"] = True
    result["receivers"] = {}
    for mac, rx in r.get("receivers", {}).items():
        item = _select(rx, _RX)
        if rx.get("error") or rx.get("storage_error"):
            item["failed"] = True
        if "first_anomaly" in rx or "first_anomaly_error" in rx:
            item["first_anomaly"] = observation(
                rx, report["plan"]["trace_tail"], r["round_no"]
            )
        if "receipt" in item and not (
            re.fullmatch(r"(?:IQ8CHAIN|DATA) [A-Za-z_0-9 -]{1,1024}", item["receipt"])
            and not re.search(r"[0-9a-fA-F]{32}", item["receipt"])
        ):
            item.pop("receipt")
        result["receivers"][mac] = item
    if r.get("error") or len(r.get("times", [])) > 6:
        result["failed"] = True
    if "tx_latency" in r and all(
        re.fullmatch(r"@ILAT [0-9 -]{1,80}", x) for x in r["tx_latency"]
    ):
        result["tx_latency"] = r["tx_latency"][:6]
    if "tx_latency_error" in r:
        result["latency_missing"] = True
    return result


def _arming(run, report):
    switched = _attempt(_switched, run, report)
    r = _attempt(_round, report) or {}
    return {
        "round": r,
        "switch": {
            k: {"boot": v["boot"], "op": v["last_op"]}
            for k, v in (switched or {}).items()
        },
    }


def _binding(run, arm):
    from .iq_capture_anchor import fingerprint

    plan = _plan(run)
    r = arm["round"]
    tx, rx = plan["tx"], plan["rx"]
    before = run["snapshot"]["preflight"]["initial"]["before"]
    _check(
        type(r["round_no"]) is int
        and 1 <= r["round_no"] < 2**31
        and r["round_no"] == run["snapshot"]["preflight"]["initial"]["next_round"]
        and UUID(run["run_id"]).hex == r["run_id"]
        and fingerprint(plan) == r["plan_hash"]
        and _hex(r["token_sha256"], 64)
        and r["sent"] is True
        and r["same_event_verified"] is r["aligned"] is False
        and set(arm["switch"]) == set(r["receivers"]) == set(rx)
        and set(r["members"]) == set(before)
        and r["members"][tx] == before[tx]["boot"]
    )
    for mac in rx:
        step = arm["switch"][mac]
        _check(
            _hex(step["op"], 16)
            and _hex(step["boot"], 16)
            and step["boot"] == r["members"][mac] != before[mac]["boot"]
        )
    return plan


def transmission_failure(run):
    """Expose terminal TX diagnostics without treating callbacks as decoded frames."""
    arm = run["recovery"].get("anchor")
    plan = _attempt(_binding, run, arm)
    if not plan:
        return None
    r = arm["round"]
    count = 1 + sum(bool(t) for t in plan["schedule_us"])
    match = re.fullmatch(
        rf"@ISTAT {r['round_no']} (?:failed|stopped) ([0-6]) ([0-6]) {count} "
        r"([A-Z_-]{1,24}) (?:home|isolated)",
        str(r.get("tx_status", "")),
    )
    if not match or r.get("trigger_verified") is not False:
        return None
    queued, acked = int(match[1]), int(match[2])
    if not acked <= queued <= count:
        return None
    return {"queued": queued, "acked": acked, "planned": count, "fault": match[3]}


def _timing(run, arm):
    plan = _binding(run, arm)
    r = arm["round"]
    slots = plan["schedule_us"]
    events = [("R", 0), *((k, t) for k, t in zip(LABELS, slots, strict=True) if t)]
    n, count = r["round_no"], len(events)
    _check(
        not r.get("failed")
        and not r.get("stop_unconfirmed")
        and r["trigger_verified"] is True
        and r["tx_status"] == f"@ISTAT {n} done {count} {count} {count} - home"
    )
    origin = 0
    for i, ((k, t), e) in enumerate(zip(events, r["times"], strict=True)):
        target = origin + DELAY_US + t if i else 0
        slot = int(k[1]) if k.startswith("D") else 0
        start, end = e["submitted_us"], e["callback_us"]
        _check(
            all(type(e[key]) is int for key in _STEP[1:])
            and e["kind"] == k[0]
            and e["slot"] == slot
            and e["seq"] == i
            and e["scheduled_us"] == target
            and target <= start <= target + (200 if i else 0)
            and start <= end <= target + (500 if i else 4000)
        )
        if not i and plan.get("tx_origin") == "reference_callback":
            origin = end
    if "tx_latency" in r:
        _check(observations(r, slots, verified=True)["status"] == "bound")
    return True


def _verified(run, arm, lane, raw):
    plan = _binding(run, arm)
    mac = lane["mac"]
    item = arm["round"]["receivers"][mac]
    check_window(item["receipt"], PAIRS, lane["model"])
    proof = verify_capture(raw, item["receipt"], PAIRS, RATE)
    delay = rx_delay(plan["rx_lead_us"])
    _check(
        item["anchor"] is item["verified"] is True
        and not item.get("failed")
        and item.get("proxy_calibrated", False) is False
        and type(item["bytes"]) is int
        and item["bytes"] == len(raw)
        and all(
            type(item[k]) is int
            for k in ("rx_ctrl_us", "callback_us", "proxy_us", "proxy_delay_us")
        )
        and 0 <= item["rx_ctrl_us"] < 2**32
        and 0 <= item["callback_us"] < item["proxy_us"] < 2**63
        and delay <= item["proxy_delay_us"] <= delay + 100
        and item["proxy_delay_us"] == item["proxy_us"] - item["callback_us"]
        and item["payload_sha256"] == proof["sha256"]
        and encode(_select(item, proof)) == encode(proof)
    )
    return True


def _segment(run, arm, i, key, raw):
    spec = run["snapshot"]["lanes"][i - 1]
    mac = spec["mac"]
    r = arm["round"]
    valid = _attempt(_verified, run, arm, spec, raw)
    error = None if valid else "IQ_ANCHOR_LANE_UNVERIFIED"
    members = r.get("members")
    receipt = {
        "readout": "anchor",
        "board": spec["model"],
        "physical_id": mac,
        "boot_id": members.get(mac) if isinstance(members, dict) else None,
        "receipt": r.get("receivers", {}).get(mac, {}).get("receipt"),
        "verified": valid,
        "round_no": r.get("round_no"),
        "anchor_digest": digest(
            encode(
                {
                    "package_id": run["package_id"],
                    "run_id": run["run_id"],
                    "segment_id": key,
                    "lane": _select(spec, _LANE),
                    "initial": run["snapshot"]["preflight"]["initial"],
                    "round": r,
                    "switch": arm["switch"],
                }
            )
        ),
    }
    axis = archive._axis(
        {
            "item_id": spec["item_id"],
            "snapshot": {
                "preflight": {
                    "sample_count": PAIRS,
                    "sample_rate_hz": RATE,
                    "center_hz": 2462000000,
                    "order": spec["order"],
                    "order_verified": False,
                    "readout": "anchor",
                }
            },
        },
        1,
        key,
        raw,
        error,
    )
    meta = {
        **axis,
        "lane": i,
        "role": spec["role"],
        "board": spec["model"],
        "board_receipt": receipt,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "hardware_start_time": None,
        "bandwidth_hz": None,
        "spectrum_direction": None,
        "gain_db": None,
        "unmeasured_reason": "仅有各板本地时间，未测量射频时基、带宽、频谱方向和增益",
    }
    quality = snapshot_quality(raw, RATE, spec["order"]) if valid else {"warnings": []}
    quality["warnings"].append(
        "双收试验仅供研究，分量顺序未标定，同一事件与采样对齐均未验证"
    )
    quality.update(
        policy="iq-snapshot/1",
        expected_pairs=PAIRS,
        received_pairs=len(raw) // 2,
        valid_pairs=PAIRS if valid else 0,
        sync="unverified",
        integrity_error=error,
        recommendation="review" if valid else "reject",
    )
    return meta, quality, error


def _state(arm, **extra):
    return {
        "recovery": "isolated",
        "anchor": {
            **arm,
            **_FALSE,
            "trigger_verified": False,
            "storage_confirmed": False,
            "restored": False,
            **extra,
        },
    }


def save(store, run, report, payloads):
    """Commit both lanes before recovery and read back all installed bytes, even a partial lane."""
    key = run["run_id"]
    arm = _arming(run, report)
    saved = []
    for i, lane in enumerate(run["snapshot"]["lanes"], 1):
        raw = payloads.get(lane["mac"])
        if not raw:
            continue
        segment = uid()
        obj = objects.install(store, raw, "application/octet-stream")
        meta, q, err = _segment(run, arm, i, segment, raw)
        saved.append((i, segment, obj, meta, q, err, raw))
    with store.transaction(True) as cx:
        current = archive.detail(cx, key)
        intent = current["recovery"]
        reserved = (
            intent.get("recovery") == "trigger_unconfirmed"
            and _attempt(_same, run, intent.get("anchor"))
            and _attempt(_same, run, report)
            and intent["anchor"].get("switch") == report.get("switch")
            and current["snapshot"] == run["snapshot"]
            and current["state"] in ("recording", "stopping")
            and set(payloads) <= {x["mac"] for x in run["snapshot"]["lanes"]}
        )
        checkpoint = _state(arm, reserved=bool(reserved))
        for i, segment, obj, meta, q, err, _ in saved:
            asset = objects.register(cx, obj, "iq_segment", segment, "raw")
            cx.execute(
                """INSERT INTO iq_segment
                (run_id,round_no,lane,segment_id,asset_id,metadata,quality,error,created_at)
                VALUES(?,1,?,?,?,?,?,?,?)""",
                (key, i, segment, asset, encode(meta), encode(q), err, now()),
            )
        cx.execute(
            "UPDATE iq_run SET recovery=? WHERE run_id=?", (encode(checkpoint), key)
        )
        archive.update(cx, key, current["state"])
    with store.transaction() as cx:
        stored = archive.result(cx, key)
        _check(stored["recovery"] == checkpoint)
        for row, (i, sid, _, meta, q, err, raw) in zip(
            stored["segments"], saved, strict=True
        ):
            _check(
                (row["round_no"], row["lane"], row["segment_id"]) == (1, i, sid)
                and row["metadata"] == meta
                and row["quality"] == q
                and row["error"] == err
                and archive._raw(store, cx, row) == raw
            )
    _check(reserved)
    return True


def _read(run, i, raw, meta, q):
    _check(i in (1, 2))
    expect, quality, error = _segment(
        run, run["recovery"]["anchor"], i, meta["segment_id"], raw
    )
    _check(
        not error
        and encode(expect) == encode(meta)
        and set(q) == set(quality)
        and all(
            math.isclose(q[k], expected, rel_tol=1e-10, abs_tol=1e-10)
            if type(expected) is float
            else q[k] == expected
            for k, expected in quality.items()
        )
    )
    return raw


def load_lane(store, cx, run, segment):
    """An independently complete lane may be inspected despite a failed partner or a late TX."""
    raw = archive._raw(store, cx, segment)
    try:
        _check(
            run["recovery"]["anchor"]["reserved"] is True
            and segment["round_no"] == 1
            and not segment["error"]
            and segment["segment_id"] == segment["metadata"]["segment_id"]
        )
        return _read(run, segment["lane"], raw, segment["metadata"], segment["quality"])
    except _BAD as exc:
        raise Problem(
            409, "IQ_EVIDENCE_MISMATCH", "接收段、应用或触发身份与实物回执不一致"
        ) from exc


def _complete_lanes(store, cx, run):
    _check([s["lane"] for s in run["segments"]] == [1, 2])
    return [(load_lane(store, cx, run, s), s["metadata"]) for s in run["segments"]]


def outcome(store, run, report):
    """No hardware I/O. Recheck the sealed trigger, disk copies and return to CSI independently."""
    arm = _arming(run, report)
    result = _state(arm, reserved=False)
    proof = result["anchor"]
    try:
        with store.transaction() as cx:
            current = archive.result(cx, run["run_id"])
            sealed = current["recovery"]["anchor"]
            _check(
                current["snapshot"] == run["snapshot"] and sealed["reserved"] is True
            )
            if encode(_select(sealed, arm)) != encode(arm):
                # Preserve the committed checkpoint instead of replacing its
                # lane bindings with a late response from another transaction.
                return "IQ_ANCHOR_CHANGED", _state(_select(sealed, arm), reserved=True)
            proof["reserved"] = True
            if _attempt(_returned, run, report):
                proof["after"] = {
                    k: {"boot": v["boot"], "op": v["last_op"]}
                    for k, v in report["after"].items()
                }
                proof["restored"] = True
                result["recovery"] = "confirmed"
            _complete_lanes(store, cx, current)
            _check(report["storage_confirmed"] is True)
            proof["storage_confirmed"] = True
    except (*_BAD, Problem, OSError):
        return "IQ_ANCHOR_INCOMPLETE", result
    if not _attempt(_timing, run, arm):
        return "IQ_ANCHOR_TRIGGER_UNVERIFIED", result
    proof["trigger_verified"] = True
    if not proof["restored"]:
        return "IQ_ANCHOR_RESTORE_UNCONFIRMED", result
    if report.get("error"):
        return "IQ_ANCHOR_EXECUTION_FAILED", result
    proof["archive_sha256"] = digest(encode(proof))
    return None, result


def _check_trigger(m):
    """The original capture journal remains immutable, even after offline decoding."""
    snap = m["snapshot"]
    evidence = m["recovery"]
    arm = evidence["anchor"]
    before = snap["preflight"]["initial"]["before"]
    after = arm["after"]
    plan = _plan(m)
    tx = plan["tx"]
    _check(
        m["state"] in ("pending_review", "rejected", "accepted")
        and [r["decision"] for r in m["reviews"]]
        == ([] if m["state"] == "pending_review" else [m["state"]])
        and all(r["run_id"] == m["run_id"] for r in m["reviews"])
        and evidence["recovery"] == "confirmed"
        and "iqw1" not in evidence
        and "iqb1" not in evidence
        and all(
            arm[k] is True
            for k in ("reserved", "trigger_verified", "storage_confirmed", "restored")
        )
        and all(arm[k] is False for k in _FALSE)
        and arm["archive_sha256"]
        == digest(encode({k: v for k, v in arm.items() if k != "archive_sha256"}))
        and _timing(m, arm)
        and set(after) == set(before)
        and after[tx] == {"boot": before[tx]["boot"], "op": before[tx]["last_op"]}
    )
    for mac in plan["rx"]:
        _check(
            _hex(after[mac]["boot"], 16)
            and _hex(after[mac]["op"], 16)
            and len(
                {before[mac]["boot"], arm["switch"][mac]["boot"], after[mac]["boot"]}
            )
            == 3
            and arm["switch"][mac]["op"] != after[mac]["op"]
        )
    if "plan" in snap:
        _check(snap["plan"]["sync"]["required"] == snap["bench"]["station"]["required"])


def decode_input(store, cx, run):
    """Read verified original lanes in plan order. Never consult a decoder verdict here."""
    try:
        current = archive.result(cx, run["run_id"])
        _check(
            encode(_select(current, run)) == encode(_select(run, current))
            and current["error"] is None
        )
        _check_trigger(current)
        return _complete_lanes(store, cx, current)
    except _BAD as exc:
        raise Problem(
            409, "IQ_EVIDENCE_MISMATCH", "双收预约、触发或回程证据不一致"
        ) from exc


def _events(run, proof):
    # R precedes the recording window. Its callback belongs only to the TX
    # clock. Preserve each detected interval on the receiving lane's own axis.
    events = []
    for t in run["recovery"]["anchor"]["round"]["times"]:
        kind = t["kind"]
        label = f"D{t['slot']}" if kind == "D" else kind
        hits = {}
        for lane in run["snapshot"]["lanes"]:
            item = proof["receivers"][lane["mac"]]["decoded"].get(label)
            if item is not None:
                hits[lane["item_id"]] = _select(
                    item, ("first", "end", "confidence", "slice_sha256")
                )
        events.append(
            {
                **_select(t, _STEP[2:]),
                "event_id": label,
                "role": {"R": "reference", "D": "target"}.get(kind, "marker"),
                "slot_id": t["slot"],
                "callback_deadline_us": t["scheduled_us"]
                + (4000 if kind == "R" else 500),
                "status": "sent",
                "received": hits,
            }
        )
    return events


def _decoded(run, parts):
    """Only a verified offline proof changes the interpretation of a complete trigger."""
    from .iq_he_decoder import verify

    eligible = run["snapshot"]["bench"]["station"]["required"] == "same_event"
    if run["state"] == "accepted":
        _check(eligible and "decode" in run["recovery"])
    if "decode" not in run["recovery"]:
        return {**_FALSE, "sync": "unverified", "events": {"1": []}}
    proof = run["recovery"]["decode"]
    verify(run, parts, proof)
    _check(
        proof["same_event_verified"] is True
        and type(proof["relative_fit_supported"]) is bool
    )
    return {
        **_FALSE,
        "sync": "same_event",
        "same_event_verified": True,
        "relative_fit_supported": proof["relative_fit_supported"],
        "events": {"1": _events(run, proof)},
    }


def _verified_views(store, cx, run):
    parts = decode_input(store, cx, run)
    try:
        return parts, _decoded(run, parts)
    except _BAD as exc:
        raise Problem(
            409, "IQ_EVIDENCE_MISMATCH", "双收解码证明与原件、触发或计划不一致"
        ) from exc


def verify_review(store, cx, run):
    require(
        "decode" in run["recovery"],
        409,
        "IQ_ANCHOR_UNVERIFIED",
        "尚未解码确认同一事件，不能审核通过。仅供研究导出。",
    )
    _verified_views(store, cx, run)
    require(
        run["snapshot"]["bench"]["station"]["required"] == "same_event",
        409,
        "IQ_ANCHOR_UNVERIFIED",
        "相对拟合不能证明采样对齐，当前计划不能审核通过。",
    )


def view_order(run, meta):
    """Called only after checking the proof. IQ8 and the original lane metadata stay unchanged."""
    if "decode" not in run["recovery"]:
        return meta["order"]
    mac = meta["board_receipt"]["physical_id"]
    return run["recovery"]["decode"]["receivers"][mac]["order"]


def waveform(store, cx, run, segment):
    from .signal.iq import preview
    from .signal.iq_replay import event_marks

    meta = segment["metadata"]
    if "decode" in run["recovery"] or run["state"] == "accepted":
        parts, fields = _verified_views(store, cx, run)
        raw = parts[segment["lane"] - 1][0]
        events = event_marks(meta["item_id"], fields["events"]["1"])
    else:
        # Preserve a readable lane even if the peer was only partially captured.
        raw = load_lane(store, cx, run, segment)
        fields, events = _FALSE, []
    view = preview(raw, meta["rate_hz"], view_order(run, meta))
    q = segment["quality"]
    if fields["same_event_verified"]:
        q = {**q, **view["quality"], "sync": "same_event"}
        q["warnings"].append("分量顺序未硬件标定，采样对齐和绝对时间均未验证")
    return {
        **view,
        **_select(fields, _FALSE),
        "quality": q,
        "events": events,
        "order_verified": False,
        "center_hz": meta["center_hz"],
        "verified": True,
    }


def verify_package(m, parts):
    """Verify both original IQ8 lanes, then recheck the independent decoder proof if present."""
    snap = m["snapshot"]
    _check_trigger(m)
    _check(
        m["source"] == "scheduled"
        and (
            m["purpose"] == "research"
            or (m["purpose"] == "reviewed_snapshot" and m["state"] == "accepted")
        )
        and set(m["recovery"]) <= {"anchor", "recovery", "decode"}
        and "alignment" not in m
        and m["bs"] == [snap["bench"]["station"]["tx"]]
    )
    parts.sort(key=lambda p: p[1]["lane"])
    _check(
        [p[1]["lane"] for p in parts] == [1, 2]
        and len({p[1]["segment_id"] for p in parts}) == 2
        and set(m["quality"]) == {p[1]["item_id"] for p in parts}
    )
    for i, (raw, meta) in enumerate(parts, 1):
        _read(m, i, raw, meta, m["quality"][meta["item_id"]])
    fields = _decoded(m, parts)
    _check(encode(_select(m, fields)) == encode(fields))
    return {
        s["item_id"]: rx
        for s, rx in zip(snap["lanes"], snap["bench"]["station"]["rx"], strict=True)
    }


def export(store, cx, run, *, research=True):
    """Export the trigger and optional decoder proof without private handoff state."""
    try:
        snap = run["snapshot"]
        manifest = _select(
            run,
            (
                "run_id",
                "package_id",
                "item_id",
                "station_id",
                "plan_version_id",
                "plan_hash",
                "device_id",
                "rounds",
                "state",
                "reviews",
            ),
        )
        manifest.update(
            source="scheduled",
            purpose="research" if research else "reviewed_snapshot",
            recovery=_select(run["recovery"], ("recovery", "anchor", "decode")),
            snapshot={
                "bench": snap["bench"],
                "lanes": [_select(lane, _LANE) for lane in snap["lanes"]],
                "preflight": _select(snap["preflight"], ("readout", "initial")),
            },
            quality={s["metadata"]["item_id"]: s["quality"] for s in run["segments"]},
            bs=[snap["bench"]["station"]["tx"]],
        )
        _check(run["state"] == "accepted" or research)
        parts, fields = _verified_views(store, cx, run)
        manifest.update(fields)
        data = io.BytesIO()
        write_package(data, manifest, parts)
        return data.getvalue()
    except _BAD as exc:
        raise Problem(
            409, "IQ_EVIDENCE_MISMATCH", "双收触发、回程或归档证据不足，不能导出"
        ) from exc
