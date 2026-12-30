"""Bounded ESR2 research packages. Preserve each contiguous span, including gaps.

The spool SHA-256 verifies compact on-disk bytes, not transport completeness.
The independent reader reconstructs the entire index from the H5 alone.
"""

import hashlib
import json
import zlib

from ..hardware.iq_stream import CENTER, PAIRS, RATE, TERMINAL_STATUSES
from ..hardware.iq_stream_replay import SpoolReader
from .iq import MAX_SNAPSHOT_BYTES

SOURCE = "s31-esr2-spool"
MAX_RAW = 64 * 1024 * 1024
MAX_INDEX = 264 * 1024
MAX_SEGMENTS = 128
_FIELDS = (
    "recorded_pairs",
    "missing_pairs",
    "longest_pairs",
    "gaps",
    "start_known",
    "end_known",
    "complete",
    "simulated",
    "stop_confirmed",
)
_INVALID = (
    KeyError,
    IndexError,
    TypeError,
    ValueError,
    AttributeError,
    OverflowError,
    RecursionError,
)


def _check(valid):
    if not valid:
        raise ValueError("ESR2 索引、段或证据不一致")


def _encode(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _entry(row):
    """Only these fields participate in the canonical, reconstructible index."""
    if row["kind"] == "segment":
        keys = ("kind", "first_sample", "first_time_us", "byte_offset", "end_exclusive")
    else:
        _check(row["kind"] == "gap")
        keys = ("kind", "first_missing", "end_exclusive")
    return {key: row[key] for key in keys}


def _status(status, summary):
    # Do not propagate host paths, board identifiers, error text, or credentials.
    evidence = status["evidence"]
    _check(
        all(
            type(evidence.get(k, False)) is bool
            for k in ("simulated", "stop_confirmed")
        )
    )
    clean = {
        "simulated": summary["simulated"],
        "stop_confirmed": summary.get("stop_confirmed", False),
    }
    if "board_drops" in summary:
        clean["board_drops"] = summary["board_drops"]
    if "terminal" in evidence:
        end = evidence["terminal"]
        done = end["status"] == "OK"
        produced, sent = end["produced"], end["sent"]
        _check(
            clean["stop_confirmed"]
            and type(produced) is type(sent) is int
            and end["status"] in TERMINAL_STATUSES
            and summary["recorded_pairs"] <= sent * PAIRS <= produced < 2**53
            and summary["recorded_pairs"] + summary["missing_pairs"] <= produced
            and produced % PAIRS == 0
            and (not done or produced == sent * PAIRS == status["expected_end"])
            and (done or not summary["end_known"])
        )
        clean["terminal"] = {
            "status": end["status"],
            "produced": produced,
            "sent": sent,
        }
    return {
        **{
            k: summary[k]
            for k in (
                "epoch",
                "order",
                "rate_hz",
                "center_hz",
                "recorded_pairs",
                "missing_pairs",
                "longest_pairs",
                "first_sample",
                "gaps",
                "duplicates",
                "reordered",
                "late",
                "other_epoch",
                "malformed",
                "start_known",
                "end_known",
                "complete",
            )
        },
        "schema": "esr2-spool/1",
        "expected_end": status.get("expected_end"),
        "order_verified": False,
        "sha256": status["sha256"],
        "evidence": clean,
        **({"error": "source_interrupted"} if summary["failed"] else {}),
    }


def _assemble(status, timeline, chunks):
    segments = [e for e in timeline if e["kind"] == "segment"]
    _check(0 < len(segments) == len(chunks) <= MAX_SEGMENTS)
    reader = SpoolReader(status, (_encode(e) for e in timeline))
    _check(0 < reader.size <= MAX_RAW)
    for span, data in zip(segments, chunks, strict=True):
        _check(
            isinstance(data, bytes)
            and 0
            < len(data)
            == 2 * (span["end_exclusive"] - span["first_sample"])
            <= MAX_SNAPSHOT_BYTES
        )
        reader.feed(data)
    summary = reader.finish()
    stream = _status(status, summary)
    summary["stop_confirmed"] = stream["evidence"]["stop_confirmed"]
    # SpoolReader's display list is intentionally capped. The archive must keep
    # every gap, including leading and trailing ones, with no invented tail.
    gaps = [
        [e["first_missing"], e["end_exclusive"]] for e in timeline if e["kind"] == "gap"
    ]
    _check(len(gaps) == summary["gaps"])
    manifest = {
        "package_id": hashlib.sha256(_encode([stream, timeline])).hexdigest(),
        "source": SOURCE,
        "purpose": "research",
        "stream": stream,
        "quality": {"1": {name: summary[name] for name in _FIELDS}},
        "reviews": [],
        "events": {"1": []},
    }
    parts = []
    for i, (span, data) in enumerate(zip(segments, chunks, strict=True), 1):
        count = len(data) // 2
        parts.append(
            (
                data,
                {
                    "item_id": "1",
                    "round_id": "1",
                    "segment_id": f"{i:04d}",
                    "model": "S31",
                    "encoding": "int8-interleaved",
                    "order": stream["order"],
                    "order_verified": False,
                    "center_hz": CENTER,
                    "rate_hz": RATE,
                    "first_sample": span["first_sample"],
                    "first_time_us": span["first_time_us"],
                    "timebase": "receiver_local_epoch",
                    "byte_offset": span["byte_offset"],
                    "sample_count": count,
                    "valid_range": [0, count],
                    "gaps": gaps,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "crc32": f"{zlib.crc32(data):08x}",
                    "crc32_scope": "host_stored_segment",
                },
            )
        )
    return manifest, parts


def package(
    status: dict, index: bytes, raw: bytes
) -> tuple[dict, list[tuple[bytes, dict]]]:
    """Validate a complete set of spool files, even when the signal has gaps."""
    try:
        _check(isinstance(index, bytes) and 0 < len(index) <= MAX_INDEX)
        _check(isinstance(raw, bytes) and 0 < len(raw) <= MAX_RAW)
        lines = index.splitlines()
        _check(
            len(lines) <= 2 * MAX_SEGMENTS + 1
            and all(0 < len(line) <= 1024 for line in lines)
        )
        timeline = [
            _entry(json.loads(line, object_pairs_hook=_unique)) for line in lines
        ]
        chunks = []
        offset = 0
        for span in timeline:
            if span["kind"] == "segment":
                size = 2 * (span["end_exclusive"] - span["first_sample"])
                _check(0 < size <= MAX_SNAPSHOT_BYTES and span["byte_offset"] == offset)
                chunks.append(raw[offset : offset + size])
                offset += size
        _check(offset == len(raw))
        return _assemble(status, timeline, chunks)
    except _INVALID as exc:
        raise ValueError("ESR2 原始段、索引或状态无效，或超出研究包限制") from exc


def verify(manifest: dict, parts: list[tuple[bytes, dict]]) -> dict:
    """Rebuild and check the original ESR2 timeline using read_package output only."""
    try:
        _check(0 < len(parts) <= MAX_SEGMENTS)
        gaps = parts[0][1]["gaps"]
        _check(len(gaps) <= len(parts) + 1)
        timeline = [
            {"kind": "gap", "first_missing": first, "end_exclusive": end}
            for first, end in gaps
        ]
        for _, meta in parts:
            timeline.append(
                {
                    "kind": "segment",
                    "first_sample": meta["first_sample"],
                    "first_time_us": meta["first_time_us"],
                    "byte_offset": meta["byte_offset"],
                    "end_exclusive": meta["first_sample"] + meta["sample_count"],
                }
            )
        timeline.sort(key=lambda e: e["end_exclusive"])
        original, rebuilt = _assemble(
            manifest["stream"], timeline, [raw for raw, _ in parts]
        )
        _check(_encode(original) == _encode(manifest))
        for (_, expected), (_, actual) in zip(rebuilt, parts, strict=True):
            _check(_encode(expected) == _encode(actual))
        return original["quality"]["1"]
    except _INVALID as exc:
        raise ValueError("ESR2 研究包中的样本、时间轴或证据不一致") from exc
