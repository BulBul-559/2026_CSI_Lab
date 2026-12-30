"""Hub tests with a recording substitute and controlled offline verifier."""

import json
from pathlib import Path
from threading import Event

import pytest
import test_iq_anchor_archive as bench
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_iq_anchor_archive import run
from test_iq_decoded_archive import Frames
from test_layouts import rejected
from test_plans import checked

from csi_lab import iq_decode, iq_he_decoder
from csi_lab.app import create_app
from csi_lab.store import digest, encode, uid

hub = hub_fixture


def enable(hub):
    offline = hub.app.state.iq_recording.decoder
    offline.executable = Path("nonexistent/matlab.exe")
    return offline


def test_retry_uses_fresh_private_exchange_and_cleans_up(hub, monkeypatch):
    service = hub.app.state.iq_recording
    monkeypatch.setattr(bench, "MockAnchor", Frames)
    exchanges = []

    def simulate_matlab(executable, exchange):
        exchanges.append(exchange)
        if len(exchanges) == 1:
            raise TimeoutError("private error detail")
        request = json.loads((exchange / "request.json").read_bytes())
        receipt = service.anchor.receipt
        assert request["run_id"] == receipt["run_id"]
        for row in request["receivers"]:
            path = Path(row["path"])
            assert path.parent == exchange
            assert path.read_bytes() == service.anchor.payloads[row["mac"]]
        (exchange / "response.json").write_text(encode(receipt), encoding="utf8")

    monkeypatch.setattr(iq_he_decoder, "_run", simulate_matlab)
    worker = enable(hub)
    url, _, mock = run(hub, dual=False)
    done(worker)
    first = checked(hub.get(url))
    assert first["decode"]["state"] == "failed" and first["decode"]["can_start"]
    assert "private error" not in encode(first)
    assert len(exchanges) == 1 and not exchanges[0].exists()
    assert post(hub, url, first).status_code == 202
    done(worker)
    info = checked(hub.get(url))
    assert info["state"] == "pending_review"
    assert info["decode"]["state"] == "verified" and info["decode"]["can_accept"]
    assert len(set(exchanges)) == 2 and not any(p.exists() for p in exchanges)
    assert info["decode"]["targets"] == ["D1"]
    assert not info["decode"]["can_start"] and mock.calls == 1
    assert "mpdu_hex" not in encode(info)
    assert hub.get(url + "/export").status_code == 409


def done(service):
    service.pool.submit(lambda: None).result(timeout=15)


def post(hub, url, row, *, key=None):
    return hub.post(
        url + "/decode", headers=headers(key or uid(), row["version"]), json={}
    )


def stub(executable, source, parts):
    assert executable.name == "matlab.exe" and len(parts) == 2
    result = {
        "same_event_verified": True,
        "relative_fit_supported": False,
        "receivers": {
            lane["mac"]: {"order": "IQ"} for lane in source["snapshot"]["lanes"]
        },
        "run_id": source["run_id"],
        "archive_sha256": source["recovery"]["anchor"]["archive_sha256"],
        "alignment": {"error": "MARKER_UNCONFIRMED"},
    }
    return {**result, "proof_sha256": digest(encode(result))}


def test_unavailable_and_invalid_configuration(hub, tmp_path):
    for invalid in [
        Path("matlab.exe"),
        tmp_path / "missing.exe",
        Path(__file__).resolve(),
    ]:
        with pytest.raises(ValueError, match="MATLAB"):
            create_app(tmp_path / "invalid", iq_matlab=invalid)
    url, row, mock = run(hub)
    assert row["decode"]["state"] == "unavailable"
    assert not row["decode"]["can_start"]
    rejected(post(hub, url, row), 409, "IQ_DECODE_UNAVAILABLE")
    assert mock.calls == 1


def test_automatic_decode_is_offline_and_late_verdict_cannot_win(hub, monkeypatch):
    entered, release = Event(), Event()

    def slow(*args):
        entered.set()
        assert release.wait(10)
        return stub(*args)

    monkeypatch.setattr(iq_he_decoder, "decode", slow)
    monkeypatch.setattr(iq_he_decoder, "verify", lambda *_: None)
    worker = enable(hub)
    try:
        url, row, mock = run(hub, dual=False)
        assert entered.wait(5)
        assert row["decode"]["state"] == "running" and not row["decode"]["can_start"]
        assert not hub.app.state.iq_recording.current
        rejected(post(hub, url, row), 409, "IQ_DECODE_STATE")
        for decision in ("accepted", "rejected"):
            rejected(
                hub.post(
                    url + "/review",
                    headers=headers(uid(), row["version"]),
                    json={"decision": decision},
                ),
                409,
                "IQ_DECODING",
            )
        with worker.store.transaction(True) as cx:
            iq_decode.recover(cx)
    finally:
        release.set()
        done(worker)
    info = checked(hub.get(url))
    assert info["decode"]["state"] == "failed" and "中断" in info["decode"]["error"]
    assert "decode" not in info["recovery"] and info["decode"]["can_start"]
    assert info["version"] > row["version"] and mock.calls == 1


def test_manual_retry_uses_original_bytes_and_never_arms(hub, monkeypatch):
    calls = []

    def decode(*args):
        calls.append(args[2])
        if len(calls) == 1:
            raise ValueError("DECODER_TIMEOUT")
        return stub(*args)

    monkeypatch.setattr(iq_he_decoder, "decode", decode)
    monkeypatch.setattr(iq_he_decoder, "verify", lambda *_: None)
    worker = enable(hub)
    url, _, mock = run(hub)
    done(worker)
    info = checked(hub.get(url))
    assert info["decode"]["state"] == "failed" and info["decode"]["can_start"]
    saved = info["recovery"]["anchor"]
    other = client(hub.app)
    invitation = hub.post(
        "access/invitations", json={"name": "手机", "kind": "client"}
    ).json()
    auth(other, invitation["code"], "pair")
    assert not checked(other.get(url))["decode"]["can_start"]
    rejected(post(other, url, info), 403, "WRONG_SCOPE")
    assert (
        hub.post(
            url + "/decode",
            headers=headers(uid(), info["version"]),
            json={"path": "arbitrary"},
        ).status_code
        == 422
    )
    key = uid()
    start = post(hub, url, info, key=key)
    assert start.status_code == 202
    done(worker)
    assert post(hub, url, info, key=key).headers["Idempotency-Replayed"] == "true"
    rejected(post(hub, url, info), 412, "VERSION_CONFLICT")
    final = checked(hub.get(url))
    assert final["decode"]["state"] == "verified" and final["decode"]["can_accept"]
    assert not final["decode"]["relative_fit_supported"]
    assert final["decode"]["orders"] == ["IQ", "IQ"]
    assert final["decode"]["targets"] == ["D1", "D2"]
    assert "decode_status" not in final["recovery"]
    assert final["recovery"]["anchor"] == saved
    assert final["state"] == "pending_review" and final["segments"] == info["segments"]
    assert len(calls) == 2 and calls[0] == calls[1] and mock.calls == 1
    rejected(post(hub, url, final), 409, "IQ_DECODE_STATE")


def test_rejected_external_evidence_cannot_raise_grade(hub, monkeypatch):
    monkeypatch.setattr(iq_he_decoder, "decode", stub)
    worker = enable(hub)
    url, _, mock = run(hub)
    done(worker)
    row = checked(hub.get(url))
    assert row["decode"]["state"] == "failed" and not row["decode"]["can_accept"]
    assert "decode" not in row["recovery"]
    assert mock.calls == 1


def test_rolled_back_result_retires_ticket_without_rerunning(hub, monkeypatch):
    events = []
    emit = iq_decode.emit

    def fail_result(cx, kind, *args):
        events.append(kind)
        if kind == "iq.decoded":
            raise OSError("private write failure")
        return emit(cx, kind, *args)

    monkeypatch.setattr(iq_decode, "emit", fail_result)
    monkeypatch.setattr(iq_he_decoder, "decode", stub)
    monkeypatch.setattr(iq_he_decoder, "verify", lambda *_: None)
    worker = enable(hub)
    url, _, mock = run(hub)
    done(worker)
    row = checked(hub.get(url))
    assert events == ["iq.decoding", "iq.decoded", "iq.decode_failed"]
    assert row["decode"]["state"] == "failed" and row["decode"]["can_start"]
    assert "未能保存" in row["decode"]["error"]
    assert "decode" not in row["recovery"] and "private write failure" not in encode(
        row
    )
    assert mock.calls == 1 and row["state"] == "pending_review"


def read_after_restart(tmp_path, run_id):
    with (
        client(create_app(tmp_path, "first")) as h,
        h.app.state.store.transaction() as cx,
    ):
        return cx.execute(
            "SELECT recovery FROM iq_run WHERE run_id=?", (run_id,)
        ).fetchone()[0]


def test_invalid_recovery_does_not_block_hub_startup(tmp_path):
    with client(create_app(tmp_path, "first")) as h:
        auth(h)
        _, row, _ = run(h)
        with h.app.state.store.transaction(True) as cx:
            cx.execute(
                "UPDATE iq_run SET recovery='{' WHERE run_id=?", (row["run_id"],)
            )
    assert read_after_restart(tmp_path, row["run_id"]) == "{"


def test_shutdown_stops_radio_before_waiting_for_offline_work(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    calls = []

    def slow(*args):
        entered.set()
        calls.append(release.wait(10))
        return stub(*args)

    monkeypatch.setattr(iq_he_decoder, "decode", slow)
    monkeypatch.setattr(iq_he_decoder, "verify", lambda *_: None)
    with client(create_app(tmp_path, "first")) as h:
        auth(h)
        worker = enable(h)
        observe = h.app.state.iq_observe
        close = observe.close

        def stop_observation():
            assert worker.stopping.is_set()
            close()
            release.set()

        monkeypatch.setattr(observe, "close", stop_observation)
        _, row, mock = run(h)
        assert entered.wait(5)
    assert calls == [True] and mock.calls == 1
    saved = json.loads(read_after_restart(tmp_path, row["run_id"]))
    assert saved["decode_status"]["state"] == "failed" and "decode" not in saved


def test_preflight_failure_is_never_decoded_even_with_complete_raw(hub, monkeypatch):
    calls = []
    monkeypatch.setattr(iq_he_decoder, "decode", lambda *a: calls.append(a))
    worker = enable(hub)
    url, row, mock = run(hub, fault="timeout")
    done(worker)
    assert "decode" not in row and len(row["segments"]) == 2
    rejected(post(hub, url, row), 409, "IQ_DECODE_STATE")
    assert not calls and mock.calls == 1
