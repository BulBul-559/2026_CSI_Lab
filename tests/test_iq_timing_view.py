"""Offline synthetic timing receipts, with no device or MATLAB dependency."""

import json
import shutil

import pytest
from test_iq_he import _json, _make
from test_iq_partial import _failed
from test_iq_tx_latency import _timed

from tools.acceptance import iq_he, iq_partial
from tools.acceptance import iq_timing_view as view


def _snapshot(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_callbacks_and_local_rx_intervals_keep_distinct_clocks():
    sent = {
        label: {
            "scheduled_us": target,
            "submitted_delta_us": 4,
            "callback_status": "accepted",
            "callback_delta_us": callback,
        }
        for label, target, callback in [("V", 54224, 244), ("D2", 55224, 2348)]
    }
    slots = [1000, 2000, 3500, 4500, 7000]
    rx = [
        {"V": {"first": 68790 + offset}, "D2": {"first": 130860 + offset}}
        for offset in [0, 1329]
    ]
    args = (2, slots, sent, rx, ["C5", "S31"])
    gaps = list(view._intervals(*args))
    assert gaps == [(2, "V", "D2", ["C5", "S31"], 1000, [1000, 3104, 3103.5, 3103.5])]
    chart = view._interval_chart(gaps)
    assert "V → D2" in chart and chart.count("3103.50") == 2
    sent["V"]["callback_status"] = "rejected"
    assert not list(view._intervals(*args))
    sent["V"]["callback_status"] = "accepted"
    del rx[1]["V"]
    assert not list(view._intervals(*args))
    assert not view._interval_chart([])


def _latency_failure(tmp_path):
    base, handoff, reply = _failed(tmp_path, shift=-10000)
    record = iq_he._read(base / "result.json")
    record["plan"]["tx_latency"] = True
    trial = record["round"]
    n = trial["round_no"]
    reply["plan_hash"] = trial["plan_hash"] = view.fingerprint(record["plan"])
    # The R callback arrived before API return. V arrived after the deadline.
    trial["tx_latency"] = [
        f"@ILAT {n} 0 3 1900 1875",
        f"@ILAT {n} 1 52881 52931 53177",
        f"@ILAT {n} 2 53881 53901 54136",
        f"@ILAT {n} 3 55384 55459 56230",
        f"@ILAT {n} 4 -1 -1 -1",
    ]
    _json(base / "result.json", record)
    reservation = iq_he._read(base / "reservation.json")
    _json(base / "reservation.json", {**reservation, "plan": record["plan"]})
    iq_partial.prepare(base, handoff, detector="dual_ltf")
    reply["decoder"] = "<script>private</script>"
    reply["receivers"][1]["rows"][1].update(stage="format", frame="", last=0)
    _json(handoff / "response.json", reply)
    return base, handoff, record


def test_private_partial_rechecked_and_no_acceptance_or_identity(tmp_path, capsys):
    base, handoff, record = _latency_failure(tmp_path)
    originals = _snapshot(tmp_path)
    dest = tmp_path / "review.html"
    assert (
        view.main([str(tmp_path), "--partial", str(handoff), "--write", str(dest)]) == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "rounds": 1,
        "frames": 5,
        "partial_exchanges": 1,
    }
    html = dest.read_text(encoding="utf-8")
    assert html.count('scope="row"') == 5 and html.count("<table") == 1
    for text in [
        "失败 · V · 等待超时 (TIMEOUT)",
        "按 R 回调排程",
        "C5 / S31",
        "双长训练",
        "早于返回",
        "55384 → 55459",
        "提交后 5 · 耗时 75",
        "返回后 771",
        "Δ +855 · 超限",
        "[30000, 32560)",
        "Δ -500.00 µs · 超窗",
        "Δ -499.35 µs · 超窗",
        "未提交",
        "未解出",
        "不判定采集合格或同步",
    ]:
        assert text in html
    for text in (
        tmp_path.name,
        record["run_id"],
        record["round"]["token_sha256"],
        record["round"]["plan_hash"],
        *record["before"],
        "private",
        "<script",
        "http:",
        "https:",
        "mpdu",
        "same_event_verified",
        "aligned",
        "@ILAT",
        "@ITIME",
    ):
        assert text not in html
    assert _snapshot(tmp_path) == {**originals, dest: dest.read_bytes()}
    with pytest.raises(ValueError):
        view.render([base], dest)
    for folder in (base, handoff):
        with pytest.raises(ValueError):
            view.render([base], folder / "review.html")
        assert not (folder / "review.html").exists()


def test_unbound_tx_and_api_records_do_not_leak_or_imply_no_submission(tmp_path):
    base, doc, trial = _timed(tmp_path)
    n = trial["round_no"]
    trial.update(
        times=[],
        trigger_verified=False,
        tx_status=f"@ISTAT {n} failed 1 1 5 TIMEOUT home",
        failed_times=[f"@ITIME {n} 0 R 0 0 0 0 7654321 1 private"],
        tx_latency=[
            f"@ILAT {n} 0 3 19 7654321",
            *(f"@ILAT {n} {i} -1 -1 -1" for i in range(1, 5)),
        ],
    )
    _json(base / "result.json", doc)
    dest = tmp_path / "unbound.html"
    view.render([base], dest)
    html = dest.read_text(encoding="utf-8")
    assert all(k in html for k in ("原因未知", "API 记录未通过核对", "提交未知"))
    assert not any(k in html for k in ("private", "7654321", "未提交", "TIMEOUT"))
    trial["failed_times"][0] = f"@ITIME {n} 0 R 0 0 0 0 211 1"
    _json(base / "result.json", doc)
    dest = tmp_path / "partial-api.html"
    view.render([base], dest)
    html = dest.read_text(encoding="utf-8")
    assert "7654321" not in html and "211" in html and "API 记录未通过核对" in html


@pytest.mark.parametrize("reason", ["SEND", "TIMEOUT", "NACK"])
def test_api_submit_error_and_absent_callback(tmp_path, reason):
    base, doc, trial = _timed(tmp_path)
    n = trial["round_no"]
    sent = reason == "SEND"
    cb = 257 if sent else -1
    ok = 1 if sent else (0 if reason == "NACK" else -1)
    trial.update(
        times=[],
        trigger_verified=False,
        tx_status=f"@ISTAT {n} failed 1 {int(sent)} 5 {reason} home",
        failed_times=[f"@ITIME {n} 0 R 0 0 0 0 {cb} {ok}"],
        tx_latency=[
            f"@ILAT {n} 0 3 81 {cb}",
            f"@ILAT {n} 1 51001 51050 -1" if sent else f"@ILAT {n} 1 -1 -1 -1",
            *(f"@ILAT {n} {i} -1 -1 -1" for i in range(2, 5)),
        ],
    )
    _json(base / "result.json", doc)
    dest = tmp_path / "api.html"
    view.render([base], dest)
    html = dest.read_text(encoding="utf-8")
    assert "未提交" in html and "API 已核对" in html and reason in html
    if sent:
        assert "未入队" in html and "51001 → 51050" in html
    else:
        assert "时间未知" in html
        assert ("拒绝" if reason == "NACK" else "状态未知") in html


def test_full_round_only_uses_selected_verified_decoder(tmp_path):
    base, _, reply = _make(tmp_path)
    exchange = base / "decoder-dual-ltf"
    iq_he.prepare(base, exchange, detector="dual_ltf")
    _json(exchange / "response.json", reply)
    assert iq_he.verify(base, exchange)["same_event_verified"]
    dest = tmp_path / "dual.html"
    view.render([base], dest, dual_ltf=True)
    html = dest.read_text(encoding="utf-8")
    assert "完整轮解码 · 双长训练" in html and "Δ +0.65 µs" in html
    assert "相邻帧间隔" in html and "完整原件 2 / 2" in html
    legacy = tmp_path / "legacy.html"
    view.render([base], legacy)
    other = legacy.read_text(encoding="utf-8")
    assert "未提供独立解码" in other and "位置未知" in other and "+0.65" not in other


def test_no_cross_round_mix_and_no_diagnostic_on_malformed_decoder(tmp_path, capsys):
    base, handoff, _ = _latency_failure(tmp_path)
    destination = tmp_path / "unsafe.html"
    with pytest.raises(ValueError, match="DUPLICATE_HANDOFF"):
        view.render([base], destination, partial=[handoff, handoff])
    copy = tmp_path / "copy"
    shutil.copytree(base, copy)
    with pytest.raises(ValueError, match="DUPLICATE_ROUND"):
        view.render([base, copy], destination)
    response = iq_he._read(handoff / "response.json")
    response["receivers"][0]["rows"][1]["frame"] = "0" * 186
    _json(handoff / "response.json", response)
    with pytest.raises(SystemExit):
        view.main([str(base), "--partial", str(handoff), "--write", str(destination)])
    assert tmp_path.name not in capsys.readouterr().err
    request = iq_he._read(handoff / "request.json")
    _json(handoff / "request.json", {**request, "source_sha256": "0" * 64})
    with pytest.raises(ValueError, match="MISSING_ROUND"):
        view.render([base], destination, partial=[handoff])
    assert not destination.exists()
