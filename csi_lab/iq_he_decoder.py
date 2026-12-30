"""Private offline HE-SU decode for a previously verified IQB1 bench archive.

The Hub supplies an administrator-selected executable, never a command from
an API request. The trusted decoder sees raw samples only in a temporary
handoff. A subsequent proof check can recompute the waveform bindings and
relative fit but cannot reconstruct the MPDUs or certify the decoder's origin.
"""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from .hardware.iq_anchor import PAIRS, RATE, _schedule, fingerprint, receiver_models
from .signal.iq_events import (
    LABELS,
    SAMPLES_US,
    SEARCH_US,
    component_order,
    decoded_events,
    digest,
    relative_fit,
)
from .signal.iq_he import _candidates, _evidence, _require, _unique
from .store import digest as text_digest
from .store import encode

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "acceptance"
    / "matlab"
    / "iq_lab_he_decode.m"
)
_BATCH = "iq_lab_he_decode(getenv('CSI_LAB_HE_EXCHANGE'))"
_LIMIT = 8 * 1024 * 1024
_TIMEOUT = 180
_DETECTOR = "dual_ltf"
_DECODER = re.compile(r"CSI Lab HE20 v1 / MATLAB 20[0-9]{2}[ab] WLAN Toolbox")
_HASH = re.compile(r"[0-9a-f]{64}")
_BAD = (KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError)


def _inputs(run, parts):
    """Both callers already check the acquisition archive and its receipts."""
    snap = run["snapshot"]
    plan = snap["preflight"]["initial"]["plan"]
    arm = run["recovery"]["anchor"]
    shot = arm["round"]
    tx, rx = plan["tx"], plan["rx"]
    models = receiver_models(plan)
    _require(
        len(parts) == len(rx) == len(snap["lanes"]) == 2
        and len({tx, *rx}) == 3
        and all(re.fullmatch("[0-9a-f]{12}", m) for m in [tx, *rx])
        and plan["center_hz"] == 2462000000
        and plan["rate_hz"] == RATE
        and plan.get("anchor_pairs", PAIRS) == PAIRS
        and UUID(run["run_id"]).hex == shot["run_id"]
        and str(UUID(run["run_id"])) == run["run_id"]
        and _HASH.fullmatch(arm["archive_sha256"])
        and arm["archive_sha256"]
        == text_digest(encode({k: v for k, v in arm.items() if k != "archive_sha256"}))
        and _HASH.fullmatch(shot["token_sha256"])
        and fingerprint(plan) == shot["plan_hash"]
        and type(shot["round_no"]) is int
        and 1 <= shot["round_no"] < 2**31
        and set(shot["members"]) == {tx, *rx}
        and set(shot["receivers"]) == set(rx)
        and shot["trigger_verified"] is True,
        "INVALID_ROUND",
    )
    slots = plan["schedule_us"]
    _require(
        tuple(slots) == _schedule([v for v in (slots[1], slots[3]) if v])
        and all(type(v) is int for v in slots),
        "INVALID_SLOTS",
    )
    events = {}
    for label, offset in zip(LABELS, slots, strict=True):
        if offset:
            events[label] = {
                "offset_us": offset,
                "kind": label[0],
                "slot": int(label[1]) if label.startswith("D") else 0,
                "seq": len(events) + 1,
            }
    request = {
        "schema_version": 1,
        "tx": tx,
        "run_id": shot["run_id"],
        "round_no": shot["round_no"],
        "plan_hash": shot["plan_hash"],
        "detector": _DETECTOR,
        "receivers": [],
    }
    if "tx_origin" in plan:
        request.update(
            tx_origin=plan["tx_origin"], tx_origin_us=shot["times"][0]["callback_us"]
        )
    samples = {}
    for i, (lane, mac, model, (raw, meta)) in enumerate(
        zip(snap["lanes"], rx, models, parts, strict=True), 1
    ):
        _require(
            lane["mac"] == mac
            and lane["model"] == model
            and type(meta["lane"]) is int
            and meta["lane"] == i
            and isinstance(raw, bytes)
            and len(raw) == 2 * PAIRS
            and _HASH.fullmatch(meta["sha256"])
            and digest(raw)
            == meta["sha256"]
            == shot["receivers"][mac]["payload_sha256"]
            and re.fullmatch("[0-9a-f]{16}", shot["members"][mac]),
            "DECODER_BINDING",
        )
        samples[mac] = raw
        request["receivers"].append(
            {
                "mac": mac,
                "model": model,
                "boot_id": shot["members"][mac],
                "sha256": meta["sha256"],
                "candidates": _candidates(raw, _DETECTOR),
            }
        )
    _require(len(set(samples.values())) == 2, "DUPLICATE_RX_BYTES")
    return request, samples, events


def _proof(run, inputs, decoder, receivers):
    """Reconstruct the entire public proof, without retaining private MPDUs."""
    _require(_DECODER.fullmatch(decoder), "UNKNOWN_DECODER")
    request, samples, events = inputs
    _require(set(receivers) == set(samples), "DECODER_BINDING")
    orders, decoded = {}, {}
    for source in request["receivers"]:
        mac = source["mac"]
        raw, rx = samples[mac], receivers[mac]
        _require(
            set(rx) == {"order", "sha256", "decoded"}
            and rx["sha256"] == source["sha256"]
            and rx["order"] in ("IQ", "QI")
            and set(rx["decoded"]) <= set(events),
            "DECODER_BINDING",
        )
        orders[mac] = rx["order"]
        decoded[mac] = rx["decoded"]
        starts = {
            p["first"]
            for p in source["candidates"]
            if p["order"] == rx["order"] and not p["ambiguous"]
        }
        last = 0
        for label, event in events.items():
            if label not in rx["decoded"]:
                continue
            item = rx["decoded"][label]
            first, end = item["first"], item["end"]
            _require(
                set(item)
                == {"first", "end", "confidence", "mpdu_sha256", "slice_sha256"}
                and type(first) is int
                and type(end) is int
                and first in starts
                and last <= first < end <= PAIRS
                and abs(first - event["offset_us"] * SAMPLES_US)
                <= SEARCH_US * SAMPLES_US
                and 1024 <= end - first <= 500 * SAMPLES_US
                and type(item["confidence"]) in (int, float)
                and 0.8 <= item["confidence"] <= 1
                and _HASH.fullmatch(item["mpdu_sha256"])
                and digest(raw[2 * first : 2 * end]) == item["slice_sha256"],
                "INVALID_OR_PARTIAL_INTERVAL",
            )
            last = end
        # Slot, sequence and kind are part of the MAC payload. Two different
        # labels in one window cannot represent the same checked packet.
        _require(
            len({item["mpdu_sha256"] for item in decoded[mac].values()})
            == len(decoded[mac]),
            "REPEATED_FRAME",
        )
    a, b = decoded.values()
    targets = [k for k in events if k.startswith("D")]
    for k in targets:
        _require(
            k in a
            and k in b
            and a[k]["mpdu_sha256"] == b[k]["mpdu_sha256"]
            and a[k]["slice_sha256"] != b[k]["slice_sha256"]
            and abs((a[k]["end"] - a[k]["first"]) - (b[k]["end"] - b[k]["first"])) <= 2,
            "TARGET_UNCONFIRMED",
        )
    fit = relative_fit(samples, decoded, targets, orders=orders)
    _require(fit.get("error") != "TARGET_TIME_MISMATCH", "TARGET_TIME_MISMATCH")
    proof = {
        "schema_version": 1,
        "decoder": decoder,
        "detector": _DETECTOR,
        "run_id": run["run_id"],
        "archive_sha256": run["recovery"]["anchor"]["archive_sha256"],
        "same_event_verified": True,
        "relative_fit_supported": fit["relative_fit_supported"],
        "alignment": fit,
        "receivers": receivers,
    }
    return {**proof, "proof_sha256": text_digest(encode(proof))}


def _response(run, inputs, receipt):
    request, samples, events = inputs
    evidence = _evidence(request, samples, receipt)
    shot = run["recovery"]["anchor"]["round"]
    receivers = {}
    for mac, raw in samples.items():
        result = evidence["receivers"][mac]
        frames = result["frames"]
        decoded = decoded_events(
            raw, frames, events, request["tx"], shot["round_no"], shot["token_sha256"]
        )
        _require(decoded, "TARGET_UNCONFIRMED")
        receivers[mac] = {
            "order": component_order(frames),
            "sha256": result["sha256"],
            "decoded": decoded,
        }
    return _proof(run, inputs, evidence["decoder"], receivers)


def _error(exc):
    code = str(exc) if type(exc) is ValueError else ""
    return ValueError(
        code if re.fullmatch("[A-Z_0-9]{1,48}", code) else "DECODER_FAILED"
    )


def verify_response(run, parts, receipt):
    """Recompute all candidates before consuming a private, trusted decoder response."""
    try:
        return _response(run, _inputs(run, parts), receipt)
    except (*_BAD, ValueError) as exc:
        raise _error(exc) from None


def verify(run, parts, proof):
    """Reject stale, altered or extra fields, including an unreproducible fit."""
    try:
        expected = _proof(
            run, _inputs(run, parts), proof["decoder"], proof["receivers"]
        )
        _require(encode(proof) == encode(expected), "PROOF_MISMATCH")
    except (*_BAD, ValueError) as exc:
        raise _error(exc) from None


def _run(executable: Path, exchange: Path):
    _require(
        executable.is_absolute()
        and executable.name.lower() in ("matlab", "matlab.exe")
        and executable.is_file()
        and _SCRIPT.is_file()
        and not _SCRIPT.is_symlink(),
        "DECODER_UNAVAILABLE",
    )
    cmd = [str(executable)]
    if os.name == "nt":
        cmd.append("-wait")
    cmd.extend(["-sd", str(_SCRIPT.parent), "-batch", _BATCH])
    subprocess.run(
        cmd,
        shell=False,
        check=True,
        timeout=_TIMEOUT,
        cwd=_SCRIPT.parent,
        env={**os.environ, "CSI_LAB_HE_EXCHANGE": str(exchange)},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def decode(executable: Path, run: dict, parts: list[tuple[bytes, dict]]) -> dict:
    """Invoke the fixed WLAN Toolbox script in a private handoff. No shell or retries."""
    try:
        inputs = _inputs(run, parts)
        request, samples, _ = inputs
        with TemporaryDirectory(prefix="csi-lab-iq-he-") as tmp:
            exchange = Path(tmp).absolute()
            for source in request["receivers"]:
                mac = source["mac"]
                path = exchange / f"{mac}.iq8"
                path.write_bytes(samples[mac])
                source["path"] = str(path)
            (exchange / "request.json").write_bytes(encode(request).encode())
            _run(Path(executable), exchange)
            output = exchange / "response.json"
            _require(output.is_file() and not output.is_symlink(), "DECODER_FAILED")
            with output.open("rb") as fp:
                data = fp.read(_LIMIT + 1)
            _require(len(data) <= _LIMIT, "EXCHANGE_FILE")
            receipt = json.loads(data, object_pairs_hook=_unique)
        return _response(run, inputs, receipt)
    except subprocess.TimeoutExpired:
        raise ValueError("DECODER_TIMEOUT") from None
    except (*_BAD, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise _error(exc) from None
