"""Isolated Hub + synthetic IQ8, real candidate and proof checks. No MATLAB or board."""

import hashlib
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
import test_iq_anchor_archive as bench
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_events import TAG, packet
from test_layouts import rejected
from test_plans import checked

from csi_lab import iq_he_decoder
from csi_lab.hardware.iq_anchor import PAIRS, receiver_models
from csi_lab.signal import iq_h5, iq_replay
from csi_lab.signal.iq_preamble import _LONG, _SHORT
from csi_lab.store import digest, encode, uid

hub = hub_fixture


class Frames(bench.MockAnchor):
    """Insert matching OFDM preambles into the two mock lanes before saving anything."""

    markers = True
    weak_marker = False

    def execute(self, doc, pre, *, save, **kwargs):
        plan = pre["plan"]
        rng = np.random.default_rng(11)
        signal = np.r_[np.tile(_SHORT, 10), _LONG[-32:], _LONG, _LONG]
        prefix = np.column_stack((signal.real, signal.imag)) * 37
        starts = [t * 20 for t in plan["schedule_us"] if t]
        signals = rng.choice([-42, 42], (len(starts), 2560, 2)).astype(np.int8)
        updated = {}

        def record(report, payloads):
            shot = report["round"]
            shot["token_sha256"] = hashlib.sha256(TAG).hexdigest()
            responses = []
            self.receipt = {
                "schema_version": 1,
                "decoder": "CSI Lab HE20 v1 / MATLAB 2025a WLAN Toolbox",
                "run_id": shot["run_id"],
                "round_no": shot["round_no"],
                "plan_hash": shot["plan_hash"],
                "receivers": responses,
            }
            for i, (mac, model) in enumerate(
                zip(plan["rx"], receiver_models(plan), strict=True)
            ):
                raw = rng.integers(-3, 4, (PAIRS, 2), dtype=np.int8)
                rows = []
                for t, start, body in zip(
                    shot["times"][1:], starts, signals, strict=True
                ):
                    first = start + 13 * i
                    end = first + len(body)
                    raw[first:end] = body * (1 - 2 * i)
                    raw[first : first + 320] = prefix
                    if self.weak_marker and i and t["kind"] == "A":
                        raw[first + 900 : first + 1600] = rng.integers(
                            -42, 43, (700, 2), dtype=np.int8
                        )
                    frame = self.markers or t["kind"] == "D"
                    rows.append(
                        {
                            "first": first,
                            "last": end if frame else 0,
                            "order": "QI" if i else "IQ",
                            "stage": "frame" if frame else "non_he",
                            "quality": 0.95 if frame else 0,
                            "frame": packet(
                                plan["tx"],
                                shot["round_no"],
                                t["seq"],
                                t["kind"],
                                t["slot"],
                            )
                            if frame
                            else "",
                        }
                    )
                payloads[mac] = (raw[:, ::-1] if i else raw).tobytes()
                delay = shot["receivers"][mac]["proxy_delay_us"]
                item = shot["receivers"][mac] = bench._frame(
                    payloads[mac], model, delay
                )
                responses.append({"mac": mac, "rows": rows, "sha256": item["sha256"]})
            updated.update(shot)
            save(report, payloads)

        report = super().execute(doc, pre, save=record, **kwargs)
        report["round"] = updated
        return report


def _save(hub, row):
    with hub.app.state.store.transaction(True) as cx:
        cx.execute(
            "UPDATE iq_run SET recovery=? WHERE run_id=?",
            (encode(row["recovery"]), row["run_id"]),
        )


def _verified(hub, monkeypatch, *, markers=True, dual=False):
    def decode(_exe, source, parts):
        mock = hub.app.state.iq_recording.anchor
        assert [r[0] for r in parts] == list(mock.payloads.values())
        return iq_he_decoder.verify_response(source, parts, mock.receipt)

    monkeypatch.setattr(bench, "MockAnchor", Frames)
    monkeypatch.setattr(Frames, "markers", markers)
    monkeypatch.setattr(iq_he_decoder, "decode", decode)
    decoder = hub.app.state.iq_recording.decoder
    monkeypatch.setattr(decoder, "executable", Path("unused/matlab.exe"))
    url, _, mock = bench.run(hub, dual=dual)
    decoder.pool.submit(lambda: None).result(timeout=15)
    row = checked(hub.get(url))
    assert row["decode"]["state"] == "verified" and row["state"] == "pending_review"
    return url, row, mock


def _accept(hub, url, row):
    return hub.post(
        url + "/review",
        headers=headers(uid(), row["version"]),
        json={"decision": "accepted"},
    )


@pytest.mark.parametrize("dual", [True, False])
def test_verified_target_can_pass_regardless_of_fit(hub, tmp_path, monkeypatch, dual):
    url, row, mock = _verified(hub, monkeypatch, markers=dual, dual=dual)
    assert hub.get(url + "/export").status_code == 409
    assert hub.get(url + "/export?research=true").status_code == 200
    checked(_accept(hub, url, row))
    packet_ = hub.get(url + "/export")
    assert packet_.status_code == 200
    path = tmp_path / "reviewed.h5"
    path.write_bytes(packet_.content)
    m, parts = iq_h5.read_package(path)
    assert m["sync"] == "same_event" and not m["aligned"]
    assert m["recovery"]["decode"] == row["recovery"]["decode"]
    assert all(k not in encode(m) for k in (TAG.hex(), "decode_status", "mpdu_hex"))
    assert [raw for raw, s in sorted(parts, key=lambda p: p[1]["lane"])] == list(
        mock.payloads.values()
    )
    assert all(s["order"] == "QI" for _, s in parts)
    report = iq_replay.describe(path)
    assert report["purpose"] == "reviewed_snapshot" and report["state"] == "accepted"
    assert report["same_event_verified"] and report["relative_fit_supported"] is dual
    if dual:
        assert "alignment" not in report
    else:
        assert report["alignment"] == {"error": "MARKER_UNCONFIRMED"}
    assert not report["sample_sync_verified"] and not report["absolute_time_verified"]
    for i, s in enumerate(report["segments"]):
        public = checked(hub.get(url + f"/preview?lane={i + 1}"))
        offline = iq_replay.preview(path, i, expected_sha256=report["sha256"])
        assert public["order"] == s["order"] == offline["order"] == ("IQ", "QI")[i]
        assert public["sha256"] == offline["sha256"] and public["verified"]
        assert s["events"] == public["events"] and not s["order_verified"]
        assert (
            public["same_event_verified"] and public["relative_fit_supported"] is dual
        )
        assert "仅供研究" not in encode(public["quality"])
        targets = [event for event in s["events"] if event["role"] == "target"]
        assert [e["id"] for e in targets] == (["D1", "D2"] if dual else ["D1"])
        assert targets[0]["first"] == 40000 + i * 13
    assert mock.calls == 1


def test_weak_marker_replay_excludes_identifiers(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(Frames, "weak_marker", True)
    url, row, _ = _verified(hub, monkeypatch, dual=True)
    packet_ = hub.get(url + "/export?research=true")
    assert packet_.status_code == 200
    path = tmp_path / "weak.h5"
    path.write_bytes(packet_.content)
    report = iq_replay.describe(path)
    assert report["same_event_verified"] and not report["relative_fit_supported"]
    issue = report["alignment"]
    assert row["decode"]["alignment"] == issue
    assert set(issue) == {"error", "failed_marker", "confidence", "threshold"}
    assert issue["error"] == "MARKER_AMBIGUOUS_OR_WEAK"
    assert issue["failed_marker"] == "A"
    assert 0 <= issue["confidence"] < issue["threshold"] == 0.8


def test_aligned_does_not_pass_on_relative_fit(hub, tmp_path, monkeypatch):
    setup = bench.setup

    def aligned(client):
        w, body = setup(client)
        body["plan"]["sync"]["required"] = "aligned"
        return w, body

    monkeypatch.setattr(bench, "setup", aligned)
    url, row, _ = _verified(hub, monkeypatch, dual=True)
    assert row["recovery"]["decode"]["relative_fit_supported"]
    rejected(_accept(hub, url, row), 409, "IQ_ANCHOR_UNVERIFIED")
    assert hub.get(url + "/export").status_code == 409
    path = tmp_path / "research.h5"
    path.write_bytes(hub.get(url + "/export?research=true").content)
    report = iq_replay.describe(path)
    assert report["purpose"] == "research" and report["same_event_verified"]
    assert report["relative_fit_supported"] and not report["sample_sync_verified"]


def test_reject_inconsistent_or_foreign_claims(hub, tmp_path, monkeypatch):
    url, row, _ = _verified(hub, monkeypatch)
    path = tmp_path / "real.h5"
    path.write_bytes(hub.get(url + "/export?research=true").content)
    original, parts = iq_h5.read_package(path)
    for issue in (
        "fit",
        "archive",
        "hit",
        "sync",
        "order",
        "missing",
        "scope",
        "clock",
        "status",
    ):
        m = deepcopy(original)
        proof = m["recovery"]["decode"]
        match issue:
            case "fit":
                proof["alignment"]["fit"]["offset_samples"] += 2
                proof.pop("proof_sha256")
                proof["proof_sha256"] = digest(encode(proof))
                row["recovery"]["decode"] = proof
                _save(hub, row)
                rejected(_accept(hub, url, row), 409, "IQ_EVIDENCE_MISMATCH")
                for suffix in ("/export?research=true", "/preview?lane=2"):
                    assert hub.get(url + suffix).status_code == 409
            case "archive":
                m["recovery"]["anchor"]["restored"] = False
            case "hit":
                next(iter(m["events"]["1"][1]["received"].values()))["first"] += 1
            case "sync":
                m["sync"] = "aligned"
            case "order":
                next(iter(proof["receivers"].values()))["order"] = "IQ"
                proof["proof_sha256"] = "f" * 64
            case "missing":
                m["recovery"].pop("decode")
            case "scope":
                m["purpose"] = "reviewed_snapshot"
            case "clock":
                m["sample_sync_verified"] = True
            case "status":
                m["recovery"]["decode_status"] = {"state": "failed"}
        path = tmp_path / (issue + ".h5")
        iq_h5.write_package(path, m, parts)
        with pytest.raises(ValueError):
            iq_replay.describe(path)


def test_decode_status_does_not_escape_to_research(hub, tmp_path):
    url, row, _ = bench.run(hub)
    row["recovery"]["decode_status"] = {"state": "failed", "error": "private-message"}
    _save(hub, row)
    data = hub.get(url + "/export?research=true")
    assert data.status_code == 200 and b"private-message" not in data.content
    path = tmp_path / "status.h5"
    path.write_bytes(data.content)
    assert not iq_replay.describe(path)["same_event_verified"]
    assert "decode_status" not in iq_h5.read_package(path)[0]["recovery"]
