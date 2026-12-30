"""S31 reference-callback bench with two synthetic C5 captures, no RF."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_iq_anchor import Board, execute
from test_iq_anchor_cli import Wire, scheduled
from test_iq_he import _json, _make

from csi_lab.iq_schedule import BenchPlan
from csi_lab.signal.iq_h5 import read_package
from csi_lab.signal.iq_receipt import verify_capture
from tools.acceptance import iq_anchor as cli
from tools.acceptance import (
    iq_anchor_report,
    iq_events,
    iq_he,
    iq_pair_h5,
    iq_timing_view,
)
from tools.acceptance.iq_build_bench import PRIORITY_TAIL

ORIGIN = "reference_callback"
PROFILE = {
    "tx_model": "S31",
    "rx_models": ["C5", "C5"],
    "tx_origin": ORIGIN,
    "rx_lead_us": 100,
}


class S31Wire(Wire):
    def open(self, port, baud):
        assert self.boards[port].model == "S31" and baud == 921_600
        return super().open(port, 4_000_000)


def bench(tmp_path, *, short=False):
    wire = S31Wire()
    basic = scheduled(wire, tmp_path, short=short)
    tx, rx = basic["tx"], basic["rx"]
    wire.boards[tx].model = "S31"
    path = tmp_path / "c5-pair.json"
    c5 = json.loads(path.read_bytes())
    if not short:
        c5.update(
            trace_plan=True,
            priority_plan=True,
            anchor_ninth_pairs=8640,
            anchor_tail=PRIORITY_TAIL,
        )
        _json(path, c5)
    s31 = dict(c5, target="s31")
    s31["csi"]["commands"].extend(["@IPREPC ", "@IREADY "])
    _json(tmp_path / "s31-pair.json", s31)
    return wire, tx, rx


def station(plan):
    def point(mac, i):
        return {
            "mac": mac,
            "site_id": str(i) * 36,
            "code": f"P{i}",
            "planned_xyz_m": [1.0, 2.0, 3.0],
            "reference": "test",
        }

    return BenchPlan(
        schema_version="iq-station/1",
        plan_version_id="a" * 36,
        station_id="b" * 36,
        ordinal=1,
        plan_hash="0" * 64,
        tx=point(plan["tx"], 1),
        rx=[dict(point(m, i), role=f"R{i}") for i, m in enumerate(plan["rx"], 2)],
        center_hz=2462000000,
        sample_count=179456,
        slots_us=[2000],
        required="same_event",
        **PROFILE,
    ).document()


def test_explicit_versus_legacy_station_and_fingerprint(tmp_path):
    wire, tx, rx = bench(tmp_path)
    old = cli.layout(wire, tx, rx, tmp_path, [2000], 500)
    assert set(PROFILE).intersection(old) == {"rx_lead_us"}
    plan = cli.layout(wire, tx, rx, tmp_path, [2000], 100, tx_origin=ORIGIN)
    assert {k: plan[k] for k in PROFILE} == PROFILE
    assert cli.fingerprint(plan) != cli.fingerprint(old)
    path = tmp_path / "station.json"
    doc = station(plan)
    _json(path, doc)
    published = cli.from_station(wire, path, tmp_path)
    assert published == {**plan, "published": doc}
    for obj in (published, old):
        parsed = json.loads(json.dumps(obj))
        assert iq_pair_h5._plan(parsed) == parsed
    assert not wire.messages and not wire.history
    profile = iq_anchor_report._profile(cli.preflight(wire, published))
    assert {k: profile[k] for k in PROFILE} == PROFILE
    assert profile["rx_delay_us"] == 49900 and profile["anchor_pairs"] == 179456
    assert wire.history == [(tx, b"MINFO\n"), (tx, b"IREADY\n")]
    assert all(cmd == ["MINFO"] for _, cmd in wire.messages)
    wire.ready = wire.ready.replace(b" 71 ", b" 7 ")
    with pytest.raises(ValueError, match="S31.*HE20"):
        cli.preflight(wire, published)
    assert not any(cmd.startswith(b"IPREP") for _, cmd in wire.history)


def test_no_implicit_callback_or_fallback(tmp_path):
    wire, tx, rx = bench(tmp_path)
    plan = cli.layout(wire, tx, rx, tmp_path, [2000], 100, tx_origin=ORIGIN)
    invalid = [
        {"tx_model": "C5"},
        {"rx_models": ["C5", "S31"]},
        {"tx_origin": "submission"},
        {"anchor_pairs": 163840},
        {"rate_hz": 10_000_000},
        {"center_hz": 2437000000},
        {"rx_lead_us": 500},
        {"rx_lead_us": 100.0},
    ]
    for other in [
        *({**plan, **change} for change in invalid),
        *({k: v for k, v in plan.items() if k != name} for name in PROFILE),
    ]:
        with pytest.raises(ValueError):
            cli.preflight(wire, other)
    for receivers, lead in [(rx[:1], 100), (rx, 0), (rx, 101)]:
        with pytest.raises(ValueError):
            cli.layout(wire, tx, receivers, tmp_path, [2000], lead, tx_origin=ORIGIN)
    c5 = tmp_path / "c5-pair.json"
    s31 = tmp_path / "s31-pair.json"
    # A marker in an RX manifest must not qualify the sender.
    _json(c5, {**iq_he._read(s31), "target": "c5"})
    pair = iq_he._read(s31)
    pair["csi"]["commands"].remove("@IPREPC ")
    _json(s31, pair)
    with pytest.raises(ValueError, match="IPREPC"):
        cli.layout(wire, tx, rx, tmp_path, [2000], 100, tx_origin=ORIGIN)
    assert not wire.history and not wire.messages


def test_short_pair_refused_before_uart(tmp_path):
    wire, tx, rx = bench(tmp_path, short=True)
    with pytest.raises(ValueError):
        cli.layout(wire, tx, rx, tmp_path, [2000], 100, tx_origin=ORIGIN)
    assert not wire.history and not wire.messages


@pytest.mark.parametrize("fault", ["", "unshifted", "timeout"])
def test_iprepc_one_shot(fault):
    tx, a, b = (Board(i) for i in range(3))
    tx.ep = replace(tx.ep, model="S31")
    tx.error = fault
    result = execute([tx, a, b], lead=100, tx_origin=ORIGIN)
    assert tx.calls.count("IPREPC") == tx.calls.count("IGO") == 1
    assert "IPREP" not in tx.calls and a.arm_delay == b.arm_delay == 49900
    assert result["trigger_verified"] is (not fault)
    if not fault:
        assert result["times"][0]["callback_us"] == 120
        assert result["times"][1]["scheduled_us"] == 51120


def _synthetic(tmp_path, orders):
    # Use the existing long-window preamble generator. Rebuild the second
    # synthetic receipt in C5 format before starting a fresh decoder exchange.
    base, _, reply = _make(
        tmp_path, models=("C5", "S31"), orders=orders, reference_callback_us=417
    )
    record = iq_he._read(base / "result.json")
    plan = record["plan"]
    plan.update(PROFILE)
    shot = record["round"]
    a, b = (shot["receivers"][mac] for mac in plan["rx"])
    raw = (base / b["file"]).read_bytes()
    receipt = a["receipt"].rsplit(" ", 1)[0] + " " + b["crc32"]
    for key in ("nodes", "clock_pairs", "backlog", "elapsed_us"):
        b.pop(key, None)
    b.update(verify_capture(raw, receipt, cli.PAIRS, cli.RATE), receipt=receipt)
    reply["plan_hash"] = shot["plan_hash"] = cli.fingerprint(plan)
    reservation = iq_he._read(base / "reservation.json")
    _json(base / "reservation.json", {**reservation, "plan": plan})
    _json(base / "result.json", record)
    exchange = base / "decoder-dual-ltf"
    iq_he.prepare(base, exchange, "dual_ltf")
    _json(exchange / "response.json", reply)
    return base, exchange, record


@pytest.mark.parametrize("orders", [("QI", "IQ"), ("IQ", "IQ")])
def test_s31_timebase_preserves_rx_axis_and_both_orders(tmp_path, orders):
    base, exchange, record = _synthetic(tmp_path, orders)
    proof = iq_he.verify(base, exchange)
    assert proof["same_event_verified"] and proof["relative_fit_supported"]
    h5 = tmp_path / "s31.h5"
    assert iq_pair_h5.archive(base, exchange, write=h5)["readback_verified"]
    manifest, parts = read_package(h5)
    assert manifest["plan"] == record["plan"]
    assert manifest["transmitter"]["model"] == "S31"
    assert manifest["transmitter"]["tx_origin_us"] == 417
    assert (
        not manifest["absolute_time_verified"] and not manifest["sample_sync_verified"]
    )
    assert all(meta["model"] == "C5" and len(raw) == 358912 for raw, meta in parts)
    assert all(meta["trigger"]["proxy_delay_us"] == 49900 for _, meta in parts)
    (events,) = manifest["events"].values()
    assert events[0]["scheduled_us"] == 0 and events[0]["callback_deadline_us"] == 4000
    d1 = next(event for event in events if event["event_id"] == "D1")
    assert d1["scheduled_us"] == 52417 and d1["callback_deadline_us"] == 52917
    assert sorted(r["first"] for r in d1["received"].values()) == [40000, 40013]
    (group,) = iq_anchor_report.summarize([base], dual_ltf=True)["groups"]
    assert group["same_event_verified"] == 1
    assert {k: group["profile"][k] for k in PROFILE} == PROFILE
    assert group["timing"]["tx_D1_callback_us"]["min"] == 200
    output = tmp_path / "timing.html"
    iq_timing_view.render([base], output, dual_ltf=True)
    page = output.read_text(encoding="utf-8")
    assert "发射 S31" in page and "按 R 回调排程" in page and "C5 / C5" in page
    evidence = iq_he._read(exchange / "evidence.json")
    for mac, order in zip(record["plan"]["rx"], orders, strict=True):
        for frame in evidence["receivers"][mac]["frames"]:
            assert frame.pop("order") == order
    assert not iq_events.audit(base, evidence)["same_event_verified"]
    for index, late in ((0, 4001), (1, 501)):
        corrupt = deepcopy(record)
        event = corrupt["round"]["times"][index]
        event["callback_us"] = event["scheduled_us"] + late
        with pytest.raises(ValueError, match="INVALID_TX_TIMING"):
            iq_events._schedule_check(corrupt)
