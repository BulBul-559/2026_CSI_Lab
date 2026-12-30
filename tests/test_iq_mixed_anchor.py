"""Mixed receiver preflight and UART evidence without radio hardware."""

import json
from dataclasses import replace

import pytest
from test_iq_anchor import Board, execute
from test_iq_anchor_cli import Wire, scheduled

from csi_lab.hardware import iq_anchor as bench
from tools.acceptance import iq_anchor as cli
from tools.acceptance import iq_anchor_report
from tools.acceptance.iq_build_bench import PRIORITY_TAIL


def mixed_boards():
    tx, a, b = (Board(i) for i in range(3))
    b.ep = replace(b.ep, model="S31")
    b.reply = f"DATA 179456 {b.crc} 90 1 8973 179454"
    return tx, a, b


@pytest.mark.parametrize("reverse", [False, True])
def test_both_wire_formats_independently_verified(reverse):
    tx, a, b = mixed_boards()
    result = execute([tx, *((b, a) if reverse else (a, b))])
    assert result["trigger_verified"] and not result["same_event_verified"]
    for d in (a, b):
        rx = result["receivers"][d.mac]
        assert rx["board"] == d.ep.model and rx["raw"] == d.raw
        assert d.calls.count("IARM") == 1
    assert tx.calls.count("IGO") == 1


@pytest.mark.parametrize("defect", ["wrong-board", "wrong-nodes", "wrong-span", "crc"])
def test_one_invalid_receiver_must_not_pass_or_retry(defect):
    tx, a, b = mixed_boards()
    b.reply = {
        "wrong-board": a.reply,
        "wrong-nodes": b.reply.replace(" 90 ", " 91 "),
        "wrong-span": b.reply.replace("179454", "179456"),
        "crc": b.reply.replace(b.crc, "00000000"),
    }[defect]
    result = execute([tx, a, b])
    assert not result["trigger_verified"] and result["receivers"][a.mac]["verified"]
    failed = result["receivers"][b.mac]
    assert failed["error"] and not failed["verified"]
    assert failed["raw"] == (b.raw if defect == "crc" else b"")
    assert b.calls.count("IARM") == tx.calls.count("IGO") == 1


def test_unsupported_topologies_never_touch_uart():
    tx, a, b = mixed_boards()
    with pytest.raises(ValueError):
        execute([tx, a], tx_origin="reference_callback")
    with pytest.raises(ValueError):
        execute([tx, a, b], tx_origin="other")
    with pytest.raises(ValueError):
        execute([tx, a, b], pairs=bench.SHORT_PAIRS)
    with pytest.raises(ValueError):
        execute([tx, b])
    tx.ep = replace(tx.ep, model="S31")
    with pytest.raises(ValueError):
        execute([tx, b, a])
    assert not (tx.calls or a.calls or b.calls)


@pytest.mark.parametrize("error", [None, "unshifted", "timeout"])
def test_reference_callback_timing_must_match(error):
    tx, a, b = mixed_boards()
    tx.error = error
    result = execute([tx, a, b], lead=100, tx_origin="reference_callback")
    assert tx.calls.count("IPREPC") == tx.calls.count("IGO") == 1
    assert "IPREP" not in tx.calls and a.arm_delay == b.arm_delay == 49900
    assert result["trigger_verified"] is (error is None)
    if error == "timeout":
        assert " 51120 " in result["failed_times"][1]
    elif error == "unshifted":
        assert "不属于本轮" in result["error"]
    else:
        assert [row["scheduled_us"] for row in result["times"]] == [
            0,
            51120,
            52120,
            53620,
            54620,
            57120,
        ]


def test_callback_mode_never_falls_back(tmp_path):
    w, tx, a, b = config(tmp_path)
    with pytest.raises(ValueError, match="IPREPC"):
        cli.layout(w, tx, [a, b], tmp_path, [2000], 100, tx_origin="reference_callback")
    plan = cli.layout(w, tx, [a, b], tmp_path, [2000])
    for bad in (None, "", "unknown"):
        with pytest.raises(ValueError):
            bench.receiver_models({**plan, "tx_origin": bad})
    with pytest.raises(ValueError):
        bench.receiver_models({"rx": [a, b], "tx_origin": "reference_callback"})
    assert not w.history and not w.messages


class MixedWire(Wire):
    def open(self, port, baud):
        assert baud == (2_000_000 if self.boards[port].model == "S31" else 4_000_000)
        return super().open(port, 4_000_000)


def config(tmp_path, *, reset="uart_rts", short=False, **changes):
    w = MixedWire()
    original = scheduled(w, tmp_path, short=short)
    tx, (a, b) = original["tx"], original["rx"]
    w.boards[b].model = "S31"
    w.boards[b].iq_reset = reset
    c5 = tmp_path / "c5-pair.json"
    manifest = json.loads(c5.read_bytes())
    s31 = dict(manifest, target="s31", s31_rx_bench=True)
    s31.update(changes)
    (tmp_path / "s31-pair.json").write_text(json.dumps(s31))
    if not short:
        manifest.update(
            trace_plan=True,
            priority_plan=True,
            anchor_tail=list(PRIORITY_TAIL),
            anchor_ninth_pairs=8640,
        )
        c5.write_text(json.dumps(manifest))
    return w, tx, a, b


@pytest.mark.parametrize(
    "invalid",
    [
        {"reset": "software"},
        {"short": True},
        {"s31_rx_bench": False},
        {"sync_bench": False},
        {"trace_plan": True},
        {"priority_plan": True},
        {"iq": {"elf_sha256": "a" * 64, "commands": ["MINFO"]}},
    ],
)
def test_unqualified_manifest_refused_before_preflight(tmp_path, invalid):
    w, tx, a, b = config(tmp_path, **invalid)
    with pytest.raises(ValueError):
        cli.layout(w, tx, [a, b], tmp_path, [2000])
    assert not w.history and not w.messages


@pytest.mark.parametrize(
    "defect", ["legacy", "secondary", "queue", "protocol", "temperature", "unsupported"]
)
def test_check_tx_before_switch(tmp_path, defect):
    w, tx, a, b = config(tmp_path)
    if defect == "legacy":
        path = tmp_path / "c5-pair.json"
        pair = json.loads(path.read_bytes())
        pair["csi"]["commands"].remove("@IREADY ")
        path.write_text(json.dumps(pair))
        with pytest.raises(ValueError, match="IREADY"):
            cli.layout(w, tx, [a, b], tmp_path, [2000])
        assert not w.history and not w.messages
        return
    plan = cli.layout(w, tx, [a, b], tmp_path, [2000])
    ticket = cli.fingerprint(cli.preflight(w, plan))
    w.ready = {
        "secondary": w.ready.replace(b" 11 0 ", b" 11 1 "),
        "queue": w.ready.replace(b"OK", b"CONTROL_QUEUE"),
        "protocol": w.ready.replace(b"71", b"7"),
        "temperature": w.ready.replace(b"34700", b"80001"),
        "unsupported": b"@ERR UNSUPPORTED\n",
    }[defect]
    with pytest.raises(ValueError, match="就绪"):
        cli.execute(w, plan, ticket, tmp_path / "invalid")
    assert all(cmd == ["MINFO"] for _, cmd in w.messages)
    assert not (tmp_path / "invalid").exists()


def test_order_bound_before_switch_and_after_restore(tmp_path, monkeypatch):
    w, tx, a, b = config(tmp_path)
    plan = cli.layout(w, tx, [b, a], tmp_path, [2000], 500)
    assert bench.receiver_models(plan) == ("S31", "C5") and plan["tx_model"] == "C5"
    for change in (
        {"tx_model": "S31"},
        {"rx_models": ["C5", "S31"]},
        {"anchor_pairs": 163840},
        {"published": {}},
        {"rx_models": ["C5", "C5"]},
    ):
        with pytest.raises(ValueError):
            cli.preflight(w, {**plan, **change})
    assert not w.history and not w.messages
    pre = cli.preflight(w, plan)
    profile = iq_anchor_report._profile(pre)
    assert profile["rx_models"] == ["S31", "C5"]
    traces = []
    monkeypatch.setattr(
        cli, "read_trace", lambda rx, *args: traces.append(rx.identity.mac)
    )

    def capture(sender, receivers, **kwargs):
        assert sender.model == "C5" and [r.model for r in receivers] == ["S31", "C5"]
        assert kwargs["rx_lead_us"] == 500
        return {"receivers": {b: {}, a: {}}}

    report = cli.execute(
        w, plan, cli.fingerprint(pre), tmp_path / "round", runner=capture
    )
    assert report["restored"] and traces == [a]
    assert all(board.running == "csi" for board in w.devices)
