"""Read-only replay of trusted, server-mounted iq-h5/1 exports.

The caller chooses the local file. Clients choose only a zero-based segment
number bound to the digest of the *whole* file. A verified read checks stored
bytes and associations, not antenna timing, calibration, or the RF experiment.
"""

import hashlib
import json
import math
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

import h5py
import numpy as np

from ..hardware.iq_anchor import (
    DELAY_US,
    RATE,
    _schedule,
    fingerprint,
    receiver_models,
    rx_delay,
)
from . import iq, iq_esr2_h5, iq_h5
from .iq_events import LABELS, SAMPLES_US, SEARCH_US, alignment_issue
from .iq_receipt import verify_capture

MAX_FILE_BYTES = 272 * 1024 * 1024
_MAX_JSON_BYTES = 12 * 1024 * 1024
_MAX_SEGMENTS = 1024
_BENCH = "iq-anchor-dual-bench"
_BLOCKS = "s31-iqb1-bench"


def _check(test):
    if not test:
        raise ValueError("IQ H5 结构、样本或关联证据不一致")


def _layout(stream):
    """Accept only the bounded, contiguous tree produced by iq_h5.write_package.

    Inspect *all* children including unrequested lanes. Never follow a soft
    link, link to another file, virtual mapping or externally stored dataset.
    Reject aliases/cycles and compressed/filter-backed data before reading.
    """
    total = metadata = segments = nodes = 0

    def walk(group, depth):
        nonlocal total, metadata, segments, nodes
        nodes += len(group)
        _check(depth <= 9 and nodes <= 12 * _MAX_SEGMENTS)
        for key in group:
            _check(isinstance(group.get(key, getlink=True), h5py.HardLink))
            item = group[key]
            _check(h5py.h5o.get_info(item.id).rc == 1)
            if isinstance(item, h5py.Group):
                walk(item, depth + 1)
                continue
            _check(
                isinstance(item, h5py.Dataset)
                and not item.external
                and not item.is_virtual
                and item.chunks is None
                and item.id.get_create_plist().get_nfilters() == 0
            )
            if key == "raw":
                _check(item.dtype == np.int8 and item.ndim == 2 and item.shape[1] == 2)
                size = item.shape[0] * 2
                total += size
                segments += 1
                _check(
                    0 < size <= iq.MAX_SNAPSHOT_BYTES
                    and total <= iq_h5._MAX_PACKAGE
                    and segments <= _MAX_SEGMENTS
                )
            else:
                _check(
                    key
                    in {
                        "manifest_json",
                        "quality_json",
                        "reviews",
                        "events",
                        "gaps",
                        "meta_json",
                    }
                    and item.shape == ()
                    and item.dtype.kind == "S"
                )
                size = item.dtype.itemsize
                metadata += size
                _check(size <= iq_h5._MAX_JSON and metadata <= _MAX_JSON_BYTES)
            _check(item.id.get_storage_size() == size)

    with h5py.File(stream, "r") as h5:
        _check(set(h5) == {"packages"})
        walk(h5, 0)
    return segments


@contextmanager
def _trusted(path):
    path = Path(path)
    _check(
        path.is_absolute()
        and path.suffix.lower() in (".h5", ".hdf5")
        and ".." not in path.parts
        and not path.drive.startswith("\\\\")
        and not any(":" in part for part in path.parts[1:])
        and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))
    )
    info = path.stat()
    _check(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and 0 < info.st_size <= MAX_FILE_BYTES
    )
    with path.open("rb") as stream:
        start = os.fstat(stream.fileno())
        _check(os.path.samestat(info, start) and start.st_size == info.st_size)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        yield stream, digest
        end = os.fstat(stream.fileno())
        _check(
            end.st_mtime_ns == start.st_mtime_ns
            and end.st_size == start.st_size
            and os.path.samestat(end, path.stat())
        )


def file_digest(path: Path) -> str:
    """Pin a trusted local file at startup without parsing its contents."""
    with _trusted(path) as (_, digest):
        return digest


def read_local_package(path, *, expected_sha256=None):
    """Check local file, H5 layout and IQ8 digests before source-specific review."""
    with _trusted(path) as (stream, digest):
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError("IQ H5 文件已变化，请重新选择")
        count = _layout(stream)
        stream.seek(0)
        manifest, parts = iq_h5.read_package(stream)
        _check(count == len(parts))
    return digest, manifest, parts


class DualTimingMismatch(ValueError):
    """Intact research package whose stored schedule contradicts the bench profile."""


def _dual_timing(m, parts):
    """Validate the declared clock origin independently of on-disk deadlines."""
    plan, tx = m["plan"], m["transmitter"]
    models = receiver_models(plan)
    requested = plan["schedule_us"]
    slots = [t for t in (requested[1], requested[3]) if t]
    callback = "tx_origin" in plan
    events = m["events"][str(m["round_no"])]
    origin = events[0]["callback_us"] if callback else 0
    _check(
        all(type(plan[k]) is int for k in ("rate_hz", "center_hz", "delay_us"))
        and plan["rate_hz"] == RATE
        and plan["center_hz"] == 2462000000
        and plan["delay_us"] == DELAY_US
        and all(type(t) is int for t in requested)
        and tuple(requested) == _schedule(slots)
        and tuple(s["model"] for _, s in parts) == models
        and ("model" in tx) == ("tx_model" in plan)
        and tx.get("model") == plan.get("tx_model")
        and "tx_origin_us" not in plan
        and ("tx_origin" in tx) == ("tx_origin_us" in tx) == callback
        and tx.get("tx_origin") == plan.get("tx_origin")
        and type(tx.get("tx_origin_us", 0)) is int
        and tx.get("tx_origin_us", 0) == origin
        and tx["timebase"]
        == (
            "tx_local_relative_to_R_submission"
            if callback
            else "tx_local_relative_to_R"
        )
        and tx["format"] == "HE20"
        and tx["bandwidth_hz"] == 20_000_000
        and m["reference"]["method"] == "IQB1"
        and m["reference"]["seq"] == 0
    )
    if "published" in plan:
        station = plan["published"]["station"]
        _check(
            station["slots_us"] == slots
            and all(type(t) is int for t in station["slots_us"])
            and all(
                (k in station) == (k in plan) and station.get(k) == plan.get(k)
                for k in ("tx_model", "rx_models", "tx_origin", "rx_lead_us")
            )
        )
    # Optional send-API diagnostics are not a second authorisation. If marked
    # bound, however, they must refer to these exact submissions and callbacks.
    if "latency" in tx:
        latency = tx["latency"]
        _check(plan.get("tx_latency") is True)
        if latency["status"] == "bound":
            rows = latency["events"]
            _check(set(rows) == {e["event_id"] for e in events})
            for event in events:
                row = rows[event["event_id"]]
                _check(
                    row["callback_us"] == event["callback_us"]
                    and row["api_enter_us"]
                    == event["submitted_us"] + row["submit_to_api_us"]
                )
        else:
            _check(
                latency["status"] in ("missing", "rejected") and latency["events"] == {}
            )

    # Timestamps stay relative to R submission. Its callback shifts only the
    # following TX deadlines, never the independent sample axes or R itself.
    offsets = [0, *(t for t in requested if t)]
    for offset, e in zip(offsets, events, strict=True):
        target = DELAY_US + origin + offset if offset else 0
        _check(
            all(
                type(e[k]) is int
                for k in (
                    "scheduled_us",
                    "submitted_us",
                    "callback_us",
                    "callback_deadline_us",
                )
            )
            and e["scheduled_us"] == target
            and e["submitted_us"] <= target + (200 if offset else 0)
            and e["callback_deadline_us"] == target + (500 if offset else 4000)
        )
        for hit in e["received"].values():
            _check(abs(hit["first"] - offset * SAMPLES_US) <= SEARCH_US * SAMPLES_US)
    delay = rx_delay(plan.get("rx_lead_us", 0))
    for _, s in parts:
        trigger = s["trigger"]
        _check(
            s["connection"] == "uart"
            and all(
                type(trigger[k]) is int
                for k in ("proxy_us", "callback_us", "proxy_delay_us")
            )
            and 0 <= trigger["callback_us"] < trigger["proxy_us"] < 2**63
            and trigger["proxy_us"] - trigger["callback_us"]
            == trigger["proxy_delay_us"]
            and delay <= trigger["proxy_delay_us"] <= delay + 100
        )


def _dual(m, parts):
    """Check both received slices against the exported decode evidence.

    The export contains slice hashes, not complete decoder receipts. Keep the
    recorded event/fit flags distinct from any new independent verification.
    """
    plan, alignment = m["plan"], m["alignment"]
    ids = plan["rx"]
    rid = str(m["round_no"])
    _check(
        m["purpose"] == "research"
        and m["state"] == "unreviewed"
        and m["run_id"] == m["package_id"]
        and m["plan_hash"] == fingerprint(plan)
        and plan["tx"]
        == m["transmitter"]["physical_id"]
        == m["reference"]["physical_id"]
        and len({plan["tx"], *ids}) == 3
        and len(ids) == len(parts) == 2
        and set(ids) == {s["item_id"] for _, s in parts}
        and [alignment["reference"], alignment["peer"]] == ids
        and m["expected_rounds"] == 1
        and type(m["round_no"]) is int
        and 1 <= m["round_no"] < 2**31
        and m["verification"]["evidence_source"] == "independent_decode"
        and m["trigger_verified"] is m["same_event_verified"] is True
        and type(m["relative_fit_supported"]) is bool
        and m["relative_fit_supported"] is alignment["relative_fit_supported"]
        and m["sample_sync_verified"] is m["absolute_time_verified"] is False
        and set(m["events"]) == set(m["quality"]) == {rid}
        and set(m["quality"][rid]) == set(ids)
    )
    if m["relative_fit_supported"]:
        common = alignment["reference_common_interval"]
        _check(
            alignment["fit"]["verified"] is True
            and set(alignment["matches"]) == {"A", "B", "V"}
            and 0 <= common[0] < common[1] <= parts[0][1]["sample_count"]
            and common[1] - common[0] == alignment["common_samples"]
        )
    else:
        _check(m["sync_requirement"] != "aligned")
    places = {}
    if "published" in plan:
        doc = plan["published"]
        station = doc["station"]
        canonical = json.dumps(
            station, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        _check(
            hashlib.sha256(canonical.encode()).hexdigest() == doc["sha256"]
            and [p["mac"] for p in station["rx"]] == ids
            and station["tx"]["mac"] == plan["tx"]
            and station["required"] == m["sync_requirement"]
            and station["center_hz"] == plan["center_hz"]
            and station["sample_count"] == plan.get("anchor_pairs", 179456)
        )
        places = {p["mac"]: p for p in station["rx"]}
    expected = [
        "R",
        *(label for label, t in zip(LABELS, plan["schedule_us"], strict=True) if t),
    ]
    events = m["events"][rid]
    _check([e["event_id"] for e in events] == expected and "D1" in expected)
    parts.sort(key=lambda part: ids.index(part[1]["item_id"]))
    for pos, (raw, s) in enumerate(parts):
        _check(
            s["physical_id"] == s["item_id"] == ids[pos]
            and s["round_id"] == rid
            and s["model"] == plan.get("rx_models", ["C5", "C5"])[pos]
            and s["rate_hz"] == plan["rate_hz"]
            and s["center_hz"] == plan["center_hz"]
            and s["sample_count"]
            == s["expected_samples"]
            == plan.get("anchor_pairs", 179456)
            and s["integrity_verified"] is True
            and s["order_verified"] is False
            and not s["gaps"]
            and not s["first_sample"]
            and s["valid_range"] == [0, len(raw) // 2]
        )
        last = 0
        for seq, event in enumerate(events):
            label = event["event_id"]
            target = label.startswith("D")
            _check(
                type(event["seq"]) is type(event["slot_id"]) is int
                and event["seq"] == seq
                and event["status"] == "sent"
                and event["role"]
                == ("target" if target else "marker" if seq else "reference")
                and event["slot_id"] == (int(label[1]) if target else 0)
                and event["scheduled_us"]
                <= event["submitted_us"]
                <= event["callback_us"]
                <= event["callback_deadline_us"]
            )
            if not seq:
                _check(not event["received"])
                continue
            received = event["received"]
            _check(set(received) <= set(ids))
            if target or m["relative_fit_supported"]:
                _check(set(received) == set(ids))
            hit = received.get(s["item_id"])
            if hit is not None:
                first, end = hit["first"], hit["end"]
                _check(
                    type(first) is type(end) is int
                    and last <= first < end <= len(raw) // 2
                    and 1024 <= end - first <= 500 * SAMPLES_US
                    and type(hit["confidence"]) in (float, int)
                    and 0.8 <= hit["confidence"] <= 1
                    and hashlib.sha256(raw[2 * first : 2 * end]).hexdigest()
                    == hit["slice_sha256"]
                )
                last = end
    # A station lookup may report a plan mismatch. Do not downgrade layout,
    # byte digest or cutout integrity errors to a mere plan mismatch.
    try:
        _dual_timing(m, parts)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise DualTimingMismatch(
            "双收站次与发射计时、接收板型或采样窗口不一致"
        ) from exc
    return places


def _receipt(raw, s, proof, *, verify=verify_capture):
    verified = verify(raw, proof["receipt"], s["sample_count"], s["rate_hz"])
    _check(
        all(verified[k] == s[k] == proof.get(k, s[k]) for k in ("sha256", "crc32"))
        and proof.get("verified", True) is True
        and proof.get("bytes_received", len(raw)) == len(raw)
    )
    return verified["board"]


def _blocks_status(m, pre, proof):
    """An IQB1 release and an application restore are distinct confirmations."""
    recovery = m["recovery"]
    _check(
        proof["original_application"] == pre["application"]
        and proof["original_boot_id"] == pre["boot_id"]
        and proof["switch"] == recovery["switch"]
        and proof["trigger_requested"] is recovery["trigger_requested"] is True
        and proof["verified"] is True
        and re.fullmatch("[0-9a-f]{16}", pre["boot_id"])
        and re.fullmatch("[0-9a-f]{16}", proof["boot_id"])
    )
    if pre["application"] == "iq":
        _check(
            proof["boot_id"] == pre["boot_id"]
            and proof["switch"] == "unchanged"
            and recovery["recovery"] == "not_needed"
            and not recovery.get("restored_boot_id")
        )
    else:
        restored = recovery["restored_boot_id"]
        _check(
            pre["application"] == "csi"
            and proof["switch"] == recovery["recovery"] == "confirmed"
            and re.fullmatch("[0-9a-f]{16}", restored)
            and len({pre["boot_id"], proof["boot_id"], restored}) == 3
        )


def _listening(m, parts):
    """Hub listener exports have one physical receiver, one segment per round."""
    snapshot = m["snapshot"]
    pre, station = snapshot["preflight"], snapshot["station"]
    wireless = pre.get("readout") == "iqw1"
    verify = verify_capture
    summary = None
    if wireless:
        from .. import iq_capture_remote

        verify = iq_capture_remote.verify_capture
    (rx,) = snapshot["plan"]["rx"]
    (place,) = station["rx"]
    parts.sort(key=lambda row: int(row[1]["round_id"]))
    _check(
        snapshot["plan"]["source"] == "listen"
        and wireless == ("iqw1" in m["recovery"])
        and wireless
        == (
            "wireless"
            in (snapshot["plan"].get("control_path"), snapshot["plan"].get("data_path"))
        )
        and station["station_id"] == m["station_id"]
        and station["plan_version_id"] == m["plan_version_id"]
        and place["role"] == rx["role"]
        and rx["device"] == m["device_id"]
        and len(parts) == m["rounds"] == snapshot["plan"]["capture"]["rounds"]
        and m["state"] in ("pending_review", "accepted", "rejected")
        and (
            m["purpose"] == "research"
            or (m["purpose"] == "reviewed_snapshot" and m["state"] == "accepted")
        )
        and [r["decision"] for r in m["reviews"]]
        == ([] if m["state"] == "pending_review" else [m["state"]])
        and all(r["run_id"] == m["run_id"] for r in m["reviews"])
    )
    for n, (raw, s) in enumerate(parts, 1):
        proof = s["board_receipt"]
        quality = m["quality"][str(n)]
        _check(
            s["item_id"] == m["item_id"]
            and s["byte_count"] == len(raw)
            and s["round_id"] == str(n)
            and proof["round"] == n
            and s["order"] == pre["order"] == proof["order"]
            and proof["application"] == "iq"
            and proof.get("readout") == pre.get("readout")
            and proof["profile"] == pre["profile"] == rx["profile"]
            and s["order_verified"] is pre["order_verified"] is proof["order_verified"]
            and s["sample_count"]
            == s["expected_pairs"]
            == pre["sample_count"]
            == proof["sample_count"]
            and s["rate_hz"] == pre["sample_rate_hz"] == proof["sample_rate_hz"]
            and s["center_hz"]
            == pre["center_hz"]
            == proof["center_hz"]
            == snapshot["plan"]["center_hz"]
            and proof["physical_id"] == pre["physical_id"]
            and proof["boot_id"] == parts[0][1]["board_receipt"]["boot_id"]
            and proof["iq_elf"] == pre["iq_elf"]
            and _receipt(raw, s, proof, verify=verify)
            == proof["board"]
            == pre["board"]
            == snapshot["model"]
            and quality["integrity_error"] is None
            and quality["valid_pairs"]
            == quality["received_pairs"]
            == quality["expected_pairs"]
            == s["sample_count"]
        )
        if wireless or pre.get("readout") == "iqb1":
            _check(
                "remote" not in m
                and m["sync"] == quality["sync"] == "not_applicable"
                and all(
                    m.get(field, False) is False
                    for field in (
                        "same_event_verified",
                        "sample_sync_verified",
                        "absolute_time_verified",
                        "relative_fit_supported",
                        "silence_verified",
                    )
                )
                and m["bs"] == m["events"][str(n)] == []
            )
        if wireless:
            # The archived IQW1 journal owns the association and hold/release
            # checks. Never infer success from an unbound transfer summary.
            _check(
                s.get("model", "C5") == s.get("board", "C5") == "C5"
                and iq_capture_remote.verified_run(m, n, s["segment_id"], proof)
            )
            summary = _transfer_summary(m["recovery"]["iqw1"][0]["wire"]["transfer"])
        elif pre.get("readout") == "iqb1" or "iqb1" in m["recovery"]:
            # Verify archived profile, pair of images, exact block geometry,
            # tag and release using the same evidence contract as the Hub.
            from .. import iq_capture_blocks

            blocks = m["recovery"]["iqb1"]
            item = blocks[n - 1]
            _check(
                len(blocks) == len(parts)
                and s.get("model", "S31") == s.get("board", "S31") == "S31"
                and iq_capture_blocks.matches(
                    m, n, s["segment_id"], proof, item, released=True
                )
            )
            if pre["iq_elf"] == iq_capture_blocks.DUAL_IQ_ELF:
                _blocks_status(m, pre, proof)
    return {m["item_id"]: place}, summary


def _wire(raw, s, source):
    wire = s.get("wire")
    if source == _BLOCKS:
        from ..iq_capture_blocks import check_bench

        cap, plan = wire["capture"], wire["plan"]
        check_bench(plan, cap)
        observed = wire["switch"]["observed"]
        _check(
            s["item_id"] == cap["mac"] == plan["mac"] == observed["mac"]
            and cap["boot"] == observed["boot"]
            and cap["iq_elf"] == plan["iq_elf"] == observed["running_elf"]
            and plan["csi_elf"] == observed["other_elf"]
            and wire["switch"]["status"] == "confirmed"
            and observed["running"] == "iq"
            and observed["state"] == "valid"
            and wire["order_verified"] is wire["silence_verified"] is False
            and s["profile"] == plan["profile"]
            and s["segment_id"] == cap["tag"]
            and s["sample_count"] == plan["sample_count"]
            and s["order"] == plan["order"]
            and s["rate_hz"] == plan["rate_hz"]
            and s["center_hz"] == plan["center_hz"]
            and cap["confirmed_bytes"] == len(raw)
            and cap["released"] is cap["verified"] is True
            and cap["abandoned"] is False
            and _receipt(raw, s, cap) == "S31" == s["board"]
        )
    elif wire is not None:
        _check(
            _receipt(raw, s, wire) == wire["board"]
            and s["sample_count"] == wire["sample_count"] == wire["expected_pairs"]
            and s["rate_hz"] == wire["rate_hz"]
            and s["center_hz"] == wire["center_hz"]
        )


def _review(row):
    decision, note, stamp = (
        row.get("decision"),
        row.get("note", ""),
        row.get("created_at"),
    )
    _check(
        decision in (None, "accepted", "rejected")
        and isinstance(note, str)
        and len(note) <= 4096
        and (stamp is None or type(stamp) is int)
    )
    return {"decision": decision, "note": note, "created_at": stamp}


def event_marks(item_id, events):
    """A compact, identity-free view of verified events on a single sample axis."""
    return [
        {
            "id": e["event_id"],
            "role": e["role"],
            "slot_id": e["slot_id"],
            "first": e["received"][item_id]["first"],
            "end": e["received"][item_id]["end"],
        }
        for e in events
        if item_id in e["received"]
    ]


def _segment(index, receiver, s, place, events, calibrated):
    model = s.get(
        "model", s.get("board", s.get("board_receipt", s.get("wire", {})).get("board"))
    )
    role, code = place.get("role"), place.get("code")
    xyz = place.get("planned_xyz_m", place.get("xyz_m"))
    _check(
        model in (None, "C5", "S31")
        and all(
            x is None or (isinstance(x, str) and len(x) <= 256) for x in (role, code)
        )
        and (
            xyz is None
            or (
                isinstance(xyz, list)
                and len(xyz) == 3
                and all(type(x) in (float, int) and math.isfinite(x) for x in xyz)
            )
        )
        and type(s["order_verified"]) is bool
        and type(s["sample_count"]) is int
        and 0 < s["rate_hz"] <= 1_000_000_000
        and 0 < s["center_hz"] <= 10_000_000_000
        and len(s["gaps"]) <= 1024
    )
    return {
        "index": index,
        "receiver": receiver,
        "model": model,
        "role": role,
        "location_code": code,
        "planned_xyz_m": xyz,
        "events": event_marks(s["item_id"], events),
        "order_verified": calibrated and s["order_verified"],
        "duration_ms": s["sample_count"] * 1000 / s["rate_hz"],
        **{
            k: s[k]
            for k in (
                "round_id",
                "segment_id",
                "first_sample",
                "sample_count",
                "rate_hz",
                "center_hz",
                "valid_range",
                "gaps",
                "order",
            )
        },
    }


def _remote_summary(m, parts):
    """Cross-check the optional C5 bench summary. Expose no raw radio log."""
    remote = m.get("remote")
    if (
        not isinstance(remote, dict)
        or remote.get("scope") != "c5-remote-passive-ch11/1"
    ):
        return None
    _check(
        m["source"] == "listen"
        and m["purpose"] == "research"
        and m["review_status"] == "unreviewed"
        and m["sync"] == "unknown"
        and m["bs"] == m["reviews"] == []
        and "snapshot" not in m
        and len(parts) == 1
        and m["silence_verified"] is False
        and m["sample_sync_verified"] is False
    )
    raw, s = parts[0]
    _check(
        s["model"] == "C5"
        and s["rate_hz"] == 20_000_000
        and s["center_hz"] == 2_462_000_000
        and s["order_verified"] is False
        and not s["gaps"]
        and s["first_sample"] == 0
        and s["valid_range"] == [0, 179456]
        and not m["events"][s["round_id"]]
        and remote["channel"] == 11
        and remote["management_traffic"] is True
        and remote["released"] is True
        and remote["restored"] is True
        and remote["status_before_crc32"] == s["crc32"] == remote["status_after_crc32"]
    )
    transfer = remote["transfer"]
    _check(
        transfer["confirmed_bytes"] == len(raw) == 358912
        and transfer["payload_bytes"] == 160
    )
    return _transfer_summary(transfer)


def _transfer_summary(transfer):
    duration = transfer["duration_ms"]
    repairs = transfer["repair_blocks"]
    _check(
        transfer["total_blocks"] == 2244
        and type(repairs) is int
        and 0 <= repairs <= 2244 * 3
        and type(duration) in (int, float)
        and 0 < duration < 50_000
    )
    return {"total_blocks": 2244, "repair_blocks": repairs, "duration_ms": duration}


def _inspect(digest, m, parts, index=None):
    source = m["source"]
    dual = source == _BENCH
    listener = source == "listen" and "snapshot" in m
    anchor = (
        isinstance(m.get("snapshot"), dict)
        and m["snapshot"].get("preflight", {}).get("readout") == "anchor"
    )
    archive_evidence = (
        isinstance(m.get("recovery"), dict)
        and ("anchor" in m["recovery"] or "decode" in m["recovery"])
    ) or any(
        isinstance(s.get("board_receipt"), dict)
        and s["board_receipt"].get("readout") == "anchor"
        for _, s in parts
    )
    _check(
        anchor == archive_evidence
        and (not anchor or source == "scheduled")
        and source
        in (
            _BENCH,
            _BLOCKS,
            iq_esr2_h5.SOURCE,
            "offline",
            "historical",
            "listen",
            "scheduled",
        )
        and ("stream" in m) == (source == iq_esr2_h5.SOURCE)
        and set(m["events"]) == {s["round_id"] for _, s in parts}
        and isinstance(m["reviews"], list)
        and len(m["reviews"]) <= 256
        and (
            listener
            or not (
                (isinstance(m.get("recovery"), dict) and "iqw1" in m["recovery"])
                or any(
                    isinstance(s.get("board_receipt"), dict)
                    and s["board_receipt"].get("readout") == "iqw1"
                    for _, s in parts
                )
            )
        )
    )
    places = {}
    stream = None
    remote = _remote_summary(m, parts)
    if dual:
        places = _dual(m, parts)
    elif anchor:
        from ..iq_anchor_archive import verify_package, view_order

        places = verify_package(m, parts)
        parts = [(raw, {**s, "order": view_order(m, s)}) for raw, s in parts]
    elif listener:
        places, remote = _listening(m, parts)
    elif source == iq_esr2_h5.SOURCE:
        stream = iq_esr2_h5.verify(m, parts)
    else:
        _check("state" not in m and not m.get("same_event_verified"))
        if source == _BLOCKS or any("wire" in s for _, s in parts):
            _check(len(parts) == 1)
            _wire(*parts[0], source)
        if source == _BLOCKS:
            _check(m["package_id"] == parts[0][1]["wire"]["capture"]["session"])
    _check(index is None or 0 <= index < len(parts))
    segments, receivers = [], {}
    for i, (raw, s) in enumerate(parts):
        if listener or anchor or source == _BLOCKS or "wire" in s:
            _check(
                not s["gaps"]
                and not s["first_sample"]
                and s["valid_range"] == [0, len(raw) // 2]
            )
        receiver = receivers.setdefault(s["item_id"], len(receivers) + 1)
        segment = _segment(
            i,
            receiver,
            s,
            places.get(s["item_id"], {}),
            m["events"][s["round_id"]] if dual or anchor else [],
            listener,
        )
        if index is None:
            # Recompute screening from samples, never copy private metadata
            # or trust an old warning list as an independent calibration.
            quality = iq.snapshot_quality(raw, s["rate_hz"], s["order"])
            segment["quality"] = {
                k: quality[k]
                for k in (
                    "rms_dbfs",
                    "dc_i",
                    "dc_q",
                    "clip_ratio",
                    "imbalance_db",
                    "warnings",
                )
            }
        segments.append(segment)
    if index is not None:
        raw, meta = parts[index]
        return {
            **iq.preview(raw, meta["rate_hz"], meta["order"]),
            "center_hz": meta["center_hz"],
            "verified": True,
            "order_verified": segments[index]["order_verified"],
        }
    issue = None
    if anchor and m["same_event_verified"] and not m["relative_fit_supported"]:
        issue = alignment_issue(m["recovery"]["decode"]["alignment"])
    return {
        "schema": iq_h5.SCHEMA,
        **({"alignment": issue} if issue is not None else {}),
        **({"remote": remote} if remote is not None else {}),
        **({"stream": stream} if stream is not None else {}),
        "sha256": digest,
        "source": source,
        "purpose": m["purpose"] if listener or anchor else "research",
        "state": m["state"] if listener or anchor else "unreviewed",
        "same_event_verified": (dual or anchor) and m["same_event_verified"],
        "relative_fit_supported": (dual or anchor) and m["relative_fit_supported"],
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "segments": segments,
        "reviews": [_review(r) for r in m["reviews"]],
    }


def _safe(path, expected_sha256, index=None):
    try:
        digest, manifest, parts = read_local_package(
            path, expected_sha256=expected_sha256
        )
        return _inspect(digest, manifest, parts, index), manifest, parts
    except (FileNotFoundError, PermissionError, DualTimingMismatch):
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RuntimeError,
        AttributeError,
        OverflowError,
    ) as exc:
        raise ValueError("IQ H5 文件不完整、已变化或不受支持，请重新核对") from exc


def verified_local_package(path: Path, *, expected_sha256: str):
    """Return the private snapshot just validated, for server-side checks only."""
    _, manifest, parts = _safe(path, expected_sha256)
    return manifest, parts


def describe(path: Path, *, expected_sha256: str | None = None) -> dict:
    """Check every lane and return a JSON-safe inventory with no raw samples."""
    public, _, _ = _safe(path, expected_sha256)
    return public


def preview(path: Path, index: int, *, expected_sha256: str) -> dict:
    """Reopen the exact file and plot only this segment, with no gap padding."""
    _check(type(index) is int and index >= 0 and isinstance(expected_sha256, str))
    public, _, _ = _safe(path, expected_sha256, index)
    return public
