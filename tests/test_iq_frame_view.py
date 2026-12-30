"""Synthetic mixed receive windows and decoder doubles, without devices."""

import json
import re
import zlib

import h5py
import numpy as np
import pytest
from test_iq_events import TAG, fixture
from test_iq_he import _json

from csi_lab.hardware.iq_anchor import RATE
from csi_lab.signal.iq_preamble import _LONG, _SHORT
from csi_lab.signal.iq_receipt import verify_capture
from tools.acceptance import iq_frame_view, iq_he, iq_pair_h5


def _mixed(tmp_path):
    # S31 first exercises both the search order and the signed time difference.
    base, decoded = fixture(tmp_path, lead=500)
    source = iq_he._read(base / "result.json")
    plan = source["plan"]
    plan.update(tx_model="C5", rx_models=["S31", "C5"])
    source["round"]["plan_hash"] = decoded["plan_hash"] = iq_he.fingerprint(plan)
    reserved = iq_he._read(base / "reservation.json")
    reserved["plan"] = plan
    _json(base / "reservation.json", reserved)
    signal = np.r_[np.tile(_SHORT, 10), _LONG[-32:], _LONG, _LONG]
    preamble = np.column_stack((signal.real, signal.imag)) * 37
    reply = {**decoded, "receivers": []}
    for i, mac in enumerate(plan["rx"]):
        path = base / (mac + ".iq8")
        raw = np.frombuffer(path.read_bytes(), np.int8).reshape(-1, 2).copy()
        rx = source["round"]["receivers"][mac]
        rows = []
        for packet in decoded["receivers"][mac]["frames"]:
            first = packet["first"]
            raw[first : first + 320] = preamble
            rows.append(
                {
                    "first": first,
                    "order": "QI" if i else "IQ",
                    "stage": "frame",
                    "quality": 0.97,
                    "frame": packet["mpdu_hex"],
                    "last": packet["end"],
                }
            )
        if i:
            # Only the central 256 pairs of B disagree. The neighbouring
            # four correlations may not be used to overrule this failure.
            mid = (rows[-1]["first"] + rows[-1]["last"]) // 2
            raw[mid - 128 : mid + 128] = np.random.default_rng(5).integers(
                -50, 51, (256, 2)
            )
            raw = raw[:, ::-1]
        data = raw.tobytes()
        path.write_bytes(data)
        crc = f"{zlib.crc32(data):08x}"
        if i:
            receipt = rx["receipt"].rsplit(" ", 1)[0] + " " + crc
        else:
            receipt = f"DATA 179456 {crc} 90 1 8973 179454"
            for k in ("missing", "check", "signature", "status"):
                rx.pop(k)
        rx.update(verify_capture(data, receipt, len(raw), RATE), receipt=receipt)
        rx["payload_sha256"] = rx["sha256"]
        reply["receivers"].append({"mac": mac, "sha256": rx["sha256"], "rows": rows})
    _json(base / "result.json", source)
    exchange = base / "decoder-dual-ltf"
    iq_he.prepare(base, exchange, "dual_ltf")
    _json(exchange / "response.json", reply)
    verified = iq_he.verify(base, exchange)
    assert verified["same_event_verified"] and not verified["relative_fit_supported"]
    iq_pair_h5.archive(base, exchange, write=base.with_suffix(".h5"))
    return base


def test_same_frames_keep_native_sample_axes_and_weak_middle(tmp_path, capsys):
    base = _mixed(tmp_path)
    sources = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    output = tmp_path / "view.html"
    assert iq_frame_view.main([str(base), "--write", str(output)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "frames": 5,
        "readback_verified": True,
        "same_event_verified": True,
        "relative_fit_supported": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
    }
    html = output.read_text(encoding="utf-8")
    view = json.loads(re.search(r"const data=(.+);", html)[1])
    assert view["reference"] == "S31"
    assert not view["fit"]
    assert [f["id"] for f in view["frames"]] == ["A", "D1", "V", "D2", "B"]
    assert [f["checked"] for f in view["frames"]] == [True, False, False, False, True]
    assert all(f["delta"] == -0.65 for f in view["frames"])
    assert view["frames"][1]["first"] == [40013, 40000]
    marker = view["frames"][-1]
    assert len(marker["scores"]) == 5
    assert marker["scores"][2] < 0.8
    assert min(marker["scores"][:2] + marker["scores"][3:]) > 0.99
    assert "原判据" in html and "尚未验证采样同步" in html
    assert "default-src 'none'" in html and "https://" not in html
    source = iq_he._read(base / "result.json")
    for secret in [
        *source["before"],
        source["run_id"],
        source["round"]["plan_hash"],
        TAG.hex(),
        tmp_path.name,
        "sha256",
        "mpdu",
        "synthetic/1",
    ]:
        assert secret not in html
    # Recompute every bin directly from the original unshifted IQ8 axes.
    for i, mac in enumerate(reversed(source["plan"]["rx"])):
        raw = np.frombuffer((base / (mac + ".iq8")).read_bytes(), np.int8)
        power = (raw.astype(float).reshape(-1, 2) ** 2).sum(axis=1) / 128**2
        for mark in view["frames"]:
            line = mark["lines"][i]
            start = min(mark["first"]) - 320
            assert line["start"] == (start + 10) / 20 and line["step"] == 1
            cropped = power[start : start + len(line["db"]) * 20].reshape(-1, 20)
            assert line["db"] == pytest.approx(
                10 * np.log10(cropped.mean(axis=1)), abs=0.005
            )
    assert all(p.read_bytes() == raw for p, raw in sources.items())
    with pytest.raises(FileExistsError):
        iq_frame_view.render(base, output)


def test_missing_frames_changed_evidence_and_corrupt_h5_never_render(tmp_path, capsys):
    base = _mixed(tmp_path)
    exchange = base / "decoder-dual-ltf"
    dest = tmp_path / "forbidden.html"
    manifest, parts = iq_pair_h5._package(base, exchange)
    proof = iq_he._read(exchange / "audit.json")
    first = manifest["plan"]["rx"][0]
    proof["receivers"][first]["decoded"]["V"]["mpdu_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="FRAME_IDENTITY_MISMATCH"):
        iq_frame_view._view(manifest, parts, proof)
    events = manifest["events"][str(manifest["round_no"])]
    events[1]["received"].popitem()
    with pytest.raises(ValueError, match="INCOMPLETE_FRAME_SET"):
        iq_frame_view._view(manifest, parts, proof)
    path = exchange / "audit.json"
    original = path.read_bytes()
    forged = json.loads(original)
    forged["relative_fit_supported"] = True
    _json(path, forged)
    with pytest.raises(ValueError, match="AUDIT_CHANGED"):
        iq_frame_view.render(base, dest)
    path.write_bytes(original)
    h5 = base.with_suffix(".h5")
    with h5py.File(h5, "r+") as file:
        package = next(iter(file["packages"].values()))
        item = next(iter(package["items"].values()))
        group = next(iter(item["rounds"].values()))
        group["segments/1/raw"][0, 0] ^= 1
    with pytest.raises(ValueError):
        iq_frame_view.render(base, dest)
    h5.unlink()
    with pytest.raises(SystemExit):
        iq_frame_view.main([str(base), "--write", str(dest)])
    error = capsys.readouterr().err
    assert "MATCHING_LOCAL_H5_REQUIRED" in error and tmp_path.name not in error
    assert not dest.exists()
