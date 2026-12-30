"""Private MATLAB handoff with generated OFDM preambles and a decoder double."""

import json
import zlib

import numpy as np
import pytest
from test_iq_events import TAG, fixture, packet

from csi_lab.hardware.iq_anchor import RATE
from csi_lab.signal.iq_preamble import _LONG, _SHORT
from csi_lab.signal.iq_receipt import verify_capture
from tools.acceptance import iq_he


def _json(path, obj):
    path.write_text(json.dumps(obj, allow_nan=False), encoding="utf-8")


def _make(
    tmp,
    shift=0,
    *,
    orders=("IQ", "QI"),
    models=None,
    conflict=False,
    reference_callback_us=None,
):
    lead = 100 if reference_callback_us is not None else (500 if models else 0)
    base, decoded = fixture(tmp, one_slot=True, short=models is None, lead=lead)
    exchange = tmp / "handoff"
    original = json.loads((base / "result.json").read_bytes())
    reply = {**decoded, "receivers": []}
    if models:
        original["plan"].update(tx_model="C5", rx_models=list(models))
        if reference_callback_us is not None:
            original["plan"]["tx_origin"] = "reference_callback"
            times = original["round"]["times"]
            times[0]["callback_us"] = reference_callback_us
            for item in times[1:]:
                for key in ("scheduled_us", "submitted_us", "callback_us"):
                    item[key] += reference_callback_us
        digest = iq_he.fingerprint(original["plan"])
        reply["plan_hash"] = original["round"]["plan_hash"] = digest
        reservation = json.loads((base / "reservation.json").read_bytes())
        reservation["plan"] = original["plan"]
        _json(base / "reservation.json", reservation)
    signal = np.r_[np.tile(_SHORT, 10), _LONG[-32:], _LONG, _LONG]
    iq = np.column_stack((signal.real, signal.imag))
    for i, mac in enumerate(original["plan"]["rx"]):
        path = base / f"{mac}.iq8"
        item = original["round"]["receivers"][mac]
        raw = np.frombuffer(path.read_bytes(), np.int8).reshape(-1, 2).copy()
        # Swap both the preamble and the marker body on QI receivers.
        if orders[i] == "QI":
            raw = raw[:, ::-1].copy()
        rows = []
        # One unrelated unclassified preamble precedes all the IQB1 frames.
        for j, row in enumerate([None, *decoded["receivers"][mac]["frames"]]):
            first = row["first"] + shift if row else 3150
            order = orders[i]
            if conflict and not i and j == 2:
                order = order[::-1]
            raw[first : first + 320] = (iq[:, ::-1] if order == "QI" else iq) * 37
            rows.append(
                {
                    "first": first,
                    "order": order,
                    "stage": "frame" if row else "non_he",
                    "quality": 0.93 if row else 0,
                    "frame": row["mpdu_hex"] if row else "",
                    "last": row["end"] + shift if row else 0,
                }
            )
        data = raw.tobytes()
        path.write_bytes(data)
        if models and models[i] == "S31":
            receipt = f"DATA 179456 {zlib.crc32(data):08x} 90 1 8973 179454"
            for key in ("missing", "check", "signature", "status"):
                item.pop(key)
        else:
            receipt = item["receipt"].rsplit(" ", 1)[0] + f" {zlib.crc32(data):08x}"
        item.update(verify_capture(data, receipt, len(raw), RATE), receipt=receipt)
        item["payload_sha256"] = item["sha256"]
        reply["receivers"].append({"mac": mac, "sha256": item["sha256"], "rows": rows})
    _json(base / "result.json", original)
    counts = iq_he.prepare(base, exchange)
    assert counts["candidate_counts"] == [5, 5]
    _json(exchange / "response.json", reply)
    return base, exchange, reply


def test_dual_ltf_preserves_original_candidates_and_requires_short_reference():
    # Disrupt the first 4 short training periods. Both long symbols remain.
    signal = np.r_[np.tile(_SHORT, 10), _LONG[-32:], _LONG, _LONG]
    signal[:64] = np.tile(_SHORT, 4) * np.repeat([1, -1, 1, -1], 16)

    def scan(x, detector=None):
        raw = (np.column_stack((x.real, x.imag)) * 37).astype(np.int8).tobytes()
        return iq_he._candidates(raw, detector)

    assert not scan(signal)
    assert scan(signal, "dual_ltf") == [{"first": 0, "order": "IQ", "ambiguous": False}]
    signal[:160] = 0
    assert not scan(signal, "dual_ltf")
    with pytest.raises(ValueError, match="UNKNOWN_DETECTOR"):
        scan(signal, "unregistered")


def test_detector_reaudit_does_not_replace_first_exchange(tmp_path):
    from tools.acceptance.iq_anchor_report import _decode

    base, x, reply = _make(tmp_path)
    before = (x / "request.json").read_bytes()
    second = base / "decoder-dual-ltf"
    iq_he.prepare(base, second, "dual_ltf")
    _json(second / "response.json", reply)
    report = iq_he.verify(base, second)
    assert report["same_event_verified"]
    assert _decode(base, True)["detector"] == "dual_ltf"
    assert (x / "request.json").read_bytes() == before
    request = json.loads((second / "request.json").read_bytes())
    del request["detector"]
    _json(second / "request.json", request)
    with pytest.raises(ValueError, match="REQUEST_CHANGED"):
        _decode(base, True)


def test_real_detector_and_private_payload_audit(tmp_path, capsys):
    base, x, _ = _make(tmp_path)
    request = json.loads((x / "request.json").read_bytes())
    assert TAG.hex() not in json.dumps(request)
    for rx in request["receivers"]:
        assert rx["path"] == str((base / f"{rx['mac']}.iq8").resolve())
    assert iq_he.main([str(base), "--verify", str(x)]) == 0
    text = capsys.readouterr().out
    report = json.loads(text)
    assert report == json.loads((x / "audit.json").read_bytes())
    assert report["same_event_verified"] and report["relative_fit_supported"]
    assert not report["sample_sync_verified"] and not report["absolute_time_verified"]
    assert TAG.hex() not in text and "mpdu_hex" not in text
    private = json.loads((x / "evidence.json").read_bytes())
    assert TAG.hex() in json.dumps(private)
    assert all(len(row["frames"]) == 4 for row in private["receivers"].values())
    with pytest.raises(ValueError, match="ALREADY_AUDITED"):
        iq_he.verify(base, x)
    with pytest.raises(FileExistsError):
        iq_he.prepare(base, x)


def test_every_row_including_unknowns_must_match(tmp_path):
    base, x, reply = _make(tmp_path)
    request = json.loads((x / "request.json").read_bytes())
    for mode in (
        "dropped",
        "duplicate",
        "first",
        "order",
        "quality",
        "hidden",
        "hash",
        "round",
        "receiver",
        "schema",
    ):
        changed = json.loads(json.dumps(reply))
        rx = changed["receivers"][0]
        rows = rx["rows"]
        match mode:
            case "dropped":
                del rows[0]
            case "duplicate":
                rows[1] = rows[0]
            case "first":
                rows[0]["first"] += 1
            case "order":
                rows[0]["order"] = "QI"
            case "quality":
                rows[1]["quality"] = 1.1
            case "hidden":
                rows[0]["frame"] = rows[1]["frame"]
            case "hash":
                rx["sha256"] = "0" * 64
            case "round":
                changed["round_no"] += 1
            case "receiver":
                changed["receivers"].reverse()
            case "schema":
                changed["schema_version"] = True
        _json(x / "response.json", changed)
        with pytest.raises(ValueError):
            iq_he.verify(base, x)
        assert not (x / "evidence.json").exists()
    request["receivers"][0]["boot_id"] = "0" * 16
    _json(x / "request.json", request)
    _json(x / "response.json", reply)
    with pytest.raises(ValueError, match="REQUEST_CHANGED"):
        iq_he.verify(base, x)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("shift", "INVALID_OR_PARTIAL_INTERVAL"),
        ("weak", "INVALID_OR_PARTIAL_INTERVAL"),
        ("bad_fcs", "MPDU_OR_FCS"),
        ("identity", "WRONG_IDENTITY"),
        ("repeated", "UNEXPECTED_OR_REPEATED_FRAME"),
    ],
)
def test_failed_evidence_never_promoted(tmp_path, case, reason):
    base, x, reply = _make(tmp_path, -10000 if case == "shift" else 0)
    rows = reply["receivers"][0]["rows"]
    if case == "weak":
        rows[1]["quality"] = 0.799
    if case == "bad_fcs":
        rows[1]["frame"] = rows[1]["frame"][:-8] + "00000000"
    if case == "identity":
        tx = json.loads((x / "request.json").read_bytes())["tx"]
        rows[1]["frame"] = packet(tx, reply["round_no"] + 1, 1, "A", 0)
    if case == "repeated":
        rows[2]["frame"] = rows[1]["frame"]
    _json(x / "response.json", reply)
    result = iq_he.verify(base, x)
    assert not result["same_event_verified"] and result["errors"] == [reason]
    assert TAG.hex() not in (x / "audit.json").read_text(encoding="utf-8")
