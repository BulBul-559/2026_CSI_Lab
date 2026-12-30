"""Synthetic paired exports plus independent-decoder doubles. No RF or device."""

import json
import struct
import zlib

import numpy as np
import pytest
from test_iq_anchor_cli import Wire, scheduled

from csi_lab.hardware.iq_anchor import DELAY_US, PAIRS, RATE
from csi_lab.signal.iq_events import LABELS, digest
from csi_lab.signal.iq_receipt import verify_capture
from tools.acceptance import iq_anchor as cli
from tools.acceptance.iq_events import audit

TAG = bytes(range(32))


def packet(tx, n, seq, kind, slot):
    src = bytes.fromhex(tx)
    frame = (
        b"\xd0\0\0\0" + b"\xff" * 6 + src + b"\xff" * 6 + b"\0\0"
        b"\x7f\x18\xfe\x34\x01\x02\x03\x04\xdd\x37\x18\xfe\x34\x04\x02"
    )
    frame += struct.pack(
        "<4scBBBI6s32s", b"IQB1", kind.encode(), 11, slot, seq, n, src, TAG
    )
    return (frame + struct.pack("<I", zlib.crc32(frame))).hex()


def fixture(tmp_path, *, one_slot=False, shift=None, repeat=False, short=False, lead=0):
    wire = Wire()
    plan = scheduled(wire, tmp_path, short=short)
    if lead:
        plan["rx_lead_us"] = lead
    pairs = 163840 if short else PAIRS
    if one_slot:
        plan["schedule_us"] = (1000, 2000, 3500, 0, 7000)
    ticket = cli.fingerprint(cli.preflight(wire, plan))
    dest = tmp_path / "capture"
    events = [(k, t) for k, t in zip(LABELS, plan["schedule_us"], strict=True) if t]
    rng = np.random.default_rng(42)
    signals = {k: rng.choice([-42, 42], (2560, 2)).astype(np.int8) for k, _ in events}
    if repeat:
        signals["V"] = signals["A"]
    decoder = {"schema_version": 1, "decoder": "synthetic/1", "receivers": {}}

    def runner(tx, rx, *, round_no, run_id, plan_hash, **kwargs):
        assert kwargs["pairs"] == pairs
        assert kwargs["rx_lead_us"] == lead
        decoder.update(round_no=round_no, run_id=run_id, plan_hash=plan_hash)
        times = []
        for index, (label, t) in enumerate([("R", 0), *events]):
            target = t + DELAY_US if index else 0
            times.append(
                {
                    "kind": label[0],
                    "slot": int(label[1]) if label.startswith("D") else 0,
                    "seq": index,
                    "scheduled_us": target,
                    "submitted_us": target,
                    "callback_us": target + 200,
                }
            )
        receivers = {}
        for i, p in enumerate(rx):
            mac = p.identity.mac
            data = rng.integers(-3, 4, (pairs, 2), dtype=np.int8)
            frames = []
            for idx, (name, t) in enumerate(events, start=1):
                start = t * 20 + i * (13 + (shift or {}).get(name, 0))
                end = start + len(signals[name])
                data[start:end] = signals[name] * (1 - 2 * i)
                row = times[idx]
                frames.append(
                    {
                        "mpdu_hex": packet(
                            tx.identity.mac, round_no, idx, row["kind"], row["slot"]
                        ),
                        "first": start,
                        "end": end,
                        "complete": True,
                        "ambiguous": False,
                        "confidence": 0.96,
                        "slice_sha256": digest(data[start:end].tobytes()),
                    }
                )
            raw = data.tobytes()
            receipt = (
                f"IQ8CHAIN {pairs} step {16 if short else 25} ready 47011 64554 dma 64552 stop {pairs} cycles {pairs * 12 + 119} "
                f"missing 0 check 1 signature 1 primed 0 staged 1 1600 14 2304 status ESP_OK crc {zlib.crc32(raw):08x}"
            )
            receivers[mac] = {
                "anchor": True,
                "verified": True,
                "receipt": receipt,
                "raw": raw,
                "rx_ctrl_us": 2**32 - 200,
                "callback_us": 100000,
                "proxy_us": 100000 + DELAY_US - lead,
                "proxy_delay_us": DELAY_US - lead,
                **verify_capture(raw, receipt, pairs, RATE),
            }
            decoder["receivers"][mac] = {
                "boot_id": p.identity.boot,
                "sha256": digest(raw),
                "frames": frames,
            }
        count = len(times)
        return {
            "run_id": run_id,
            "round_no": round_no,
            "plan_hash": plan_hash,
            "token_sha256": digest(TAG),
            "members": {p.identity.mac: p.identity.boot for p in [tx, *rx]},
            "times": times,
            "sent": True,
            "trigger_verified": True,
            "same_event_verified": False,
            "aligned": False,
            "tx_status": f"@ISTAT {round_no} done {count} {count} {count} - home",
            "receivers": receivers,
        }

    cli.execute(wire, plan, ticket, dest, runner=runner)
    return dest, decoder


def test_rx_lead_is_reserved_and_verified_without_moving_tx_slots(tmp_path):
    dest, evidence = fixture(tmp_path, short=True, lead=500)
    assert audit(dest, evidence)["relative_fit_supported"]
    path = dest / "result.json"
    report = json.loads(path.read_bytes())
    item = next(iter(report["round"]["receivers"].values()))
    item["proxy_delay_us"] += 500
    item["proxy_us"] += 500
    path.write_text(json.dumps(report))
    assert not audit(dest, evidence)["trigger_verified"]
    del report["plan"]["rx_lead_us"]
    path.write_text(json.dumps(report))
    assert audit(dest, evidence)["errors"] == ["RESERVATION_CHANGED"]


def test_energy_and_callbacks_are_never_packet_identity(tmp_path):
    dest, _ = fixture(tmp_path)
    originals = {p.name: p.read_bytes() for p in dest.iterdir()}
    result = audit(dest)
    assert result["trigger_verified"] and result["restored"]
    for board in result["receivers"].values():
        assert all(row["energy_candidate"] for row in board["energy"].values())
    assert not result["same_event_verified"] and not result["relative_fit_supported"]
    assert result["errors"] == ["NO_INDEPENDENT_DECODE"]
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == originals


@pytest.mark.parametrize("one_slot", [True, False])
@pytest.mark.parametrize("short", [True, False])
def test_same_target_and_held_out_validation_are_separate(tmp_path, one_slot, short):
    dest, evidence = fixture(tmp_path, one_slot=one_slot, short=short)
    result = audit(dest, evidence)
    assert not result["errors"]
    assert result["same_event_verified"] and result["relative_fit_supported"]
    assert not result["absolute_time_verified"] and not result["sample_sync_verified"]
    assert result["alignment"]["fit"]["offset_samples"] == 13
    assert result["alignment"]["fit"]["validation_residual_samples"] == 0
    assert result["alignment"]["common_samples"] == (163840 if short else PAIRS) - 13
    assert TAG.hex() not in json.dumps(result)
    del list(evidence["receivers"].values())[1]["frames"][2]
    partial = audit(dest, evidence)
    assert partial["same_event_verified"] and not partial["relative_fit_supported"]
    assert partial["alignment"]["error"] == "MARKER_UNCONFIRMED"


def test_v_is_independent_and_repeated_reference_not_allowed(tmp_path):
    dest, evidence = fixture(tmp_path, shift={"V": 9})
    result = audit(dest, evidence)
    assert result["same_event_verified"] and not result["relative_fit_supported"]
    fit = result["alignment"]["fit"]
    assert (
        fit["offset_samples"] == 13
        and fit["drift_ppm"] == 0
        and fit["validation_residual_samples"] == 9
    )
    (tmp_path / "repeat").mkdir()
    dest, evidence = fixture(tmp_path / "repeat", repeat=True)
    result = audit(dest, evidence)
    assert result["same_event_verified"] and not result["relative_fit_supported"]
    assert result["alignment"]["error"] == "MARKERS_NOT_DISTINCT"


def test_target_must_lie_on_verified_common_timeline(tmp_path):
    dest, evidence = fixture(tmp_path, shift={"D2": 10})
    report = audit(dest, evidence)
    assert not report["same_event_verified"] and not report["relative_fit_supported"]
    assert report["errors"] == ["TARGET_TIME_MISMATCH"]


@pytest.mark.parametrize(
    "change",
    [
        "foreign_run",
        "foreign_boot",
        "duplicate",
        "weak",
        "ambiguous",
        "truncated",
        "missing",
        "wrong_slice",
        "invalid_crc",
        "wrong_round",
        "wrong_slot",
        "wrong_seq",
        "foreign_tx",
        "foreign_token",
        "distinct_mpdu",
    ],
)
def test_invalid_or_ambiguous_decoder_input(tmp_path, change):
    dest, evidence = fixture(tmp_path)
    stream = list(evidence["receivers"].values())[1]
    frames = stream["frames"]
    row = frames[1]
    if change == "foreign_run":
        evidence["run_id"] = "other"
    elif change == "foreign_boot":
        stream["boot_id"] = "b" * 16
    elif change == "duplicate":
        frames.append(row)
    elif change == "weak":
        row["confidence"] = 0.79
    elif change == "ambiguous":
        row["ambiguous"] = True
    elif change == "truncated":
        row["complete"] = False
    elif change == "missing":
        del frames[1]
    elif change == "wrong_slice":
        row["slice_sha256"] = "1" * 64
    else:
        frame = bytearray.fromhex(row["mpdu_hex"])
        pos = {
            "invalid_crc": -1,
            "wrong_round": 47,
            "wrong_slot": 45,
            "wrong_seq": 46,
            "foreign_tx": 10,
            "foreign_token": -5,
            "distinct_mpdu": 30,
        }[change]
        frame[pos] ^= 1
        if change != "invalid_crc":
            frame[-4:] = struct.pack("<I", zlib.crc32(frame[:-4]))
        row["mpdu_hex"] = frame.hex()
    report = audit(dest, evidence)
    assert report["trigger_verified"]
    assert (
        report["errors"]
        and not report["same_event_verified"]
        and not report["relative_fit_supported"]
    )


@pytest.mark.parametrize(
    "change",
    [
        "partial",
        "timing",
        "boot",
        "delay",
        "digest",
        "path",
        "hash",
        "plan",
        "missing_tag",
    ],
)
def test_invalid_or_incomplete_original_export(tmp_path, change):
    dest, evidence = fixture(tmp_path)
    path = dest / "result.json"
    report = json.loads(path.read_bytes())
    r = report["round"]
    mac = next(iter(r["receivers"]))
    item = r["receivers"][mac]
    if change == "partial":
        raw = dest / item["file"]
        raw.write_bytes(raw.read_bytes()[:-1])
    elif change == "timing":
        r["times"][-1]["callback_us"] += 501
    elif change == "boot":
        r["members"][mac] = "old"
    elif change == "delay":
        item["proxy_delay_us"] += 1
    elif change == "digest":
        item["payload_sha256"] = "0" * 64
    elif change == "path":
        item["file"] = "../wrong"
    elif change == "hash":
        r["plan_hash"] = "c" * 64
    elif change == "plan":
        report["plan"]["tx"] = "000000000000"
    else:
        del r["token_sha256"]
    path.write_text(json.dumps(report))
    result = audit(dest, evidence)
    assert result["trigger_verified"] == (change == "missing_tag")
    assert (
        result["errors"]
        and not result["same_event_verified"]
        and not result["relative_fit_supported"]
    )
