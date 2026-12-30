"""Full-window IQB1 preamble search and independent HE decoder binding.

These functions use memory only. The request and response contain private
radio payloads. Only verified, digest-only evidence may leave the handoff.
"""

import re

import numpy as np

from .iq import decode_iq8
from .iq_events import component_order, digest
from .iq_preamble import _groups, _scan


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _candidates(raw, detector=None):
    _require(detector in (None, "dual_ltf"), "UNKNOWN_DETECTOR")
    # Same peaks as iq_preamble, before the display-only cap on listed groups.
    pairs = decode_iq8(raw, "IQ").astype(np.float64)
    pairs -= np.median(pairs, axis=0)
    hits = []
    for order, (i, q) in (("IQ", pairs.T), ("QI", pairs.T[::-1])):
        for g in _groups(_scan(i + 1j * q, dual_ltf=detector == "dual_ltf")):
            hits.append(
                {"first": g["first"], "order": order, "ambiguous": g["ambiguous"]}
            )
    return sorted(hits, key=lambda h: (h["first"], h["order"]))


def _unique(fields):
    obj = dict(fields)
    _require(len(obj) == len(fields), "DUPLICATE_KEY")
    return obj


def _frames(source, rows, raw):
    hits = source["candidates"]
    _require(isinstance(rows, list) and len(rows) == len(hits), "DECODER_ROW_COUNT")
    frames = []
    for candidate, row in zip(hits, rows, strict=True):
        first, end, quality = row["first"], row["last"], row["quality"]
        _require(
            type(first) is int
            and first == candidate["first"]
            and row["order"] == candidate["order"]
            and row["order"] in ("IQ", "QI")
            and type(quality) in (int, float)
            and 0 <= quality <= 1
            and type(end) is int
            and isinstance(row["stage"], str)
            and row["stage"].strip(),
            "DECODER_ROW_BINDING",
        )
        if row["stage"] != "frame":
            _require(row["frame"] == "", "UNDECLARED_FRAME")
            continue
        _require(
            re.fullmatch("[a-fA-F0-9]{186}", row["frame"])
            and first < end <= len(raw) // 2,
            "MPDU_OR_INTERVAL",
        )
        # Forward *all* declared MPDUs. Do not filter by expected timing,
        # identity, FCS or quality: iq_events must see and reject bad rows.
        frames.append(
            {
                "first": first,
                "end": end,
                "order": row["order"],
                "complete": True,
                "ambiguous": candidate["ambiguous"],
                "confidence": quality,
                "mpdu_hex": row["frame"],
                "slice_sha256": digest(raw[2 * first : 2 * end]),
            }
        )
    return frames


def _evidence(request, samples, receipt):
    keys = ("schema_version", "run_id", "round_no", "plan_hash")
    evidence = {k: request[k] for k in keys}
    _require(
        all(
            type(receipt[k]) is type(v) and receipt[k] == v for k, v in evidence.items()
        )
        and isinstance(receipt["decoder"], str)
        and receipt["decoder"].strip()
        and isinstance(receipt["receivers"], list)
        and len(receipt["receivers"]) == len(request["receivers"]),
        "DECODER_ROUND_BINDING",
    )
    evidence.update(decoder=receipt["decoder"], receivers={})
    if "detector" in request:
        evidence["detector"] = request["detector"]
    if "tx_origin" in request:
        # Timing comes from the verified ITIME record, not from the decoder.
        evidence.update(
            tx_origin=request["tx_origin"], tx_origin_us=request["tx_origin_us"]
        )
    for source, response in zip(
        request["receivers"], receipt["receivers"], strict=True
    ):
        mac = source["mac"]
        _require(
            mac == response["mac"] and source["sha256"] == response["sha256"],
            "DECODER_BOARD_BINDING",
        )
        evidence["receivers"][mac] = {
            "boot_id": source["boot_id"],
            "sha256": source["sha256"],
            "frames": _frames(source, response["rows"], samples[mac]),
        }
    streams = evidence["receivers"].values()
    orders = {component_order(item["frames"]) for item in streams} - {None}
    # Reproduce the legacy evidence hash for common-order C5 exchanges. Both
    # orders are still checked above and retained in response.json and IQ H5.
    if len(orders) <= 1 and all("model" not in rx for rx in request["receivers"]):
        for item in streams:
            for frame in item["frames"]:
                del frame["order"]
    return evidence
