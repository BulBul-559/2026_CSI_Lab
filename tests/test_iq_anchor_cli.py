import json
from types import SimpleNamespace

import pytest

from tools.acceptance import iq_anchor as cli
from tools.acceptance.iq_build_bench import BALANCE_TAIL, PRIORITY_TAIL
from tools.acceptance.iq_mode import SimulatedWire


class Wire(SimulatedWire):
    def __init__(self):
        super().__init__(3)
        self.boards = {
            b.mac: SimpleNamespace(
                model="C5", bridge=False, csi_elf=b.csi_elf, iq_elf=b.iq_elf, mac=b.mac
            )
            for b in self.devices
        }
        self.history = []
        self.status = b"@ISTAT 2 done 5 5 5 - home\n"
        self.ready = b"@IREADY OK 0 11 0 34700 0 0 0 71 0 1 NONE 0\n"

    def exchange(self, mac, request, timeout_s):
        return super().exchange(mac, request, min(1, timeout_s))

    def resolve(self, b):
        return b.mac

    def open(self, port, baud):
        assert baud == 4_000_000

        def write(data):
            self.history.append((port, data))
            return len(data)

        def reply(*args):
            if self.history[-1][1] == b"IREADY\n":
                return self.ready
            if self.history[-1][1] == b"ISTAT\n":
                return self.status
            return (self.ports[port].info() + "\n").encode()

        return SimpleNamespace(write=write, read_until=reply, close=lambda: None)


def scheduled(wire, tmp_path, *, bench=True, short=False):
    tx, *rx = wire.boards
    (tmp_path / "c5-pair.json").write_text(
        json.dumps(
            {
                "target": "c5",
                "sync_bench": bench,
                **(
                    {
                        "anchor_pairs": 163840,
                        "anchor_ninth_pairs": 8640,
                        "anchor_tail": BALANCE_TAIL[:7],
                    }
                    if short
                    else {}
                ),
                "csi": {"elf_sha256": "c" * 64, "commands": ["@IPREP ", "@IREADY "]},
                "iq": {"elf_sha256": "a" * 64, "commands": ["@ANCHOR "]},
            }
        )
    )
    return cli.layout(wire, tx, rx, tmp_path, (2000, 4500))


def test_plan_and_session_are_not_reusable(tmp_path):
    w = Wire()
    with pytest.raises(ValueError):
        scheduled(w, tmp_path, bench=False)
    assert not w.history and not w.messages
    plan = scheduled(w, tmp_path)
    ticket = cli.fingerprint(cli.preflight(w, plan))
    w.devices[1].boots += 1
    with pytest.raises(PermissionError):
        cli.execute(w, plan, ticket, tmp_path / "stale")
    with pytest.raises(FileExistsError):
        cli.execute(w, plan, cli.fingerprint(cli.preflight(w, plan)), tmp_path)
    assert all(cmd == ["MINFO"] for mac, cmd in w.messages)


def test_recovery_with_partial_samples_and_no_retrigger(tmp_path):
    w = Wire()
    plan = scheduled(w, tmp_path)
    ticket = cli.fingerprint(cli.preflight(w, plan))
    dest = tmp_path / "round"

    def capture(tx, rx, *, round_no, data_us, authorized, **kw):
        assert round_no == 3 and data_us == (2000, 4500) and authorized()
        assert all(p.identity.running == "iq" for p in rx)
        return {
            "trigger_verified": False,
            "receivers": {
                rx[0].identity.mac: {"verified": True, "raw": b"data"},
                rx[1].identity.mac: {"verified": False, "raw": b"d"},
            },
        }

    report = cli.execute(w, plan, ticket, dest, runner=capture)
    assert report["restored"] and not report["round"]["trigger_verified"]
    assert next(dest.glob("*.partial")).read_bytes() == b"d"
    assert next(dest.glob("*.iq8")).read_bytes() == b"data"
    assert json.loads((dest / "result.json").read_bytes())["restored"]
    assert all(b.running == "csi" for b in w.devices)
    with pytest.raises(PermissionError):
        cli.execute(w, plan, ticket, tmp_path / "old", runner=capture)


def test_no_arm_if_tx_held(tmp_path):
    w = Wire()
    plan = scheduled(w, tmp_path)
    ticket = cli.fingerprint(cli.preflight(w, plan))
    w.status = b"@ISTAT 2 ready 0 0 5 - held\n"
    with pytest.raises(ValueError):
        cli.execute(w, plan, ticket, tmp_path / "refuse")
    assert all(b.running == "csi" for b in w.devices)
    assert all(cmd in (b"ISTAT\n", b"MINFO\n") for mac, cmd in w.history)


def test_guard_scope_changes_before_reopening_uart(tmp_path):
    w = Wire()
    plan = scheduled(w, tmp_path)
    initial = cli.preflight(w, plan)
    messages = w.messages.copy()
    for ticket in (cli.scoped_ticket("old", initial), cli.fingerprint(initial)):
        with pytest.raises(PermissionError, match="Hub"):
            cli.execute(w, plan, ticket, tmp_path / "wrong", epoch="new")
        assert w.messages == messages and not w.history
    assert not (tmp_path / "wrong").exists()


def test_disk_failure_keeps_other_payload_and_defers_restore(tmp_path, monkeypatch):
    w = Wire()
    plan = scheduled(w, tmp_path)
    a, b = plan["rx"]
    dest = tmp_path / "failed"
    ticket = cli.scoped_ticket("current", cli.preflight(w, plan))
    save = cli.save

    def fail_first(path, data):
        if path.name == a + ".iq8":
            raise OSError("disk error")
        save(path, data)

    monkeypatch.setattr(cli, "save", fail_first)

    def capture(*args, **kwargs):
        return {
            "trigger_verified": True,
            "receivers": {
                a: {"raw": b"first", "verified": True},
                b: {"raw": b"second", "verified": True},
            },
        }

    result = cli.execute(w, plan, ticket, dest, epoch="current", runner=capture)
    assert not result["storage_confirmed"] and not result["restored"]
    assert result["recovery_deferred"] and result["error"] == "PAYLOAD_NOT_CONFIRMED"
    assert all(w.ports[m].running == "iq" for m in (a, b))
    assert (dest / (b + ".iq8")).read_bytes() == b"second"
    failed = json.loads((dest / "result.json").read_bytes())["round"]["receivers"][a]
    assert failed["storage_error"] and not {"raw", "file"} & failed.keys()


def test_disk_readback_detects_silent_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(type(tmp_path), "read_bytes", lambda self: b"wrong")
    with pytest.raises(OSError, match="复读"):
        cli.save(tmp_path / "probe", b"data")


def test_short_profile_is_bound_to_manifest_and_preflight(tmp_path):
    wire = Wire()
    full = scheduled(wire, tmp_path)
    short = scheduled(wire, tmp_path, short=True)
    assert short["anchor_pairs"] == 163840
    with pytest.raises(PermissionError):
        cli.execute(
            wire, short, cli.fingerprint(cli.preflight(wire, full)), tmp_path / "wrong"
        )
    path = tmp_path / "c5-pair.json"
    pair = json.loads(path.read_bytes())
    for override in (
        {"trace_plan": True},
        {"anchor_tail": BALANCE_TAIL},
        {"anchor_pairs": 163841},
    ):
        path.write_text(json.dumps({**pair, **override}))
        with pytest.raises(ValueError):
            cli.layout(wire, short["tx"], short["rx"], tmp_path, [2000])
    assert not wire.history


def test_trace_profile_bound_to_ticket(tmp_path):
    wire = Wire()
    normal = scheduled(wire, tmp_path)
    assert "trace_tail" not in normal
    path = tmp_path / "c5-pair.json"
    pair = json.loads(path.read_bytes())
    pair.update(trace_plan=True, anchor_ninth_pairs=8640, anchor_tail=BALANCE_TAIL)
    path.write_text(json.dumps(pair))
    args = (wire, normal["tx"], normal["rx"], tmp_path, [2000, 4500])
    plan = cli.layout(*args)
    assert cli.fingerprint(plan) != cli.fingerprint(normal)
    assert plan["trace_tail"] == list(BALANCE_TAIL)
    priority = {**pair, "priority_plan": True, "anchor_tail": PRIORITY_TAIL}
    path.write_text(json.dumps(priority))
    assert cli.layout(*args)["trace_tail"] == list(PRIORITY_TAIL)
    for key in ("trace_plan", "priority_plan"):
        path.write_text(json.dumps({**priority, key: False}))
        with pytest.raises(ValueError):
            cli.layout(*args)
    pair["anchor_tail"] = BALANCE_TAIL[:-1]
    path.write_text(json.dumps(pair))
    with pytest.raises(ValueError):
        cli.layout(*args)


@pytest.mark.parametrize("fault", ["", "mixed", "slack", "timeout"])
def test_diagnostic_is_read_only_and_never_replaces_capture_error(fault):
    item = {
        "verified": False,
        "anchor": True,
        "error": "missing signature",
        "receipt": "IQ8CHAIN 179456 step 17 ready 46416 63862 check 0 signature 0 bytes 0",
    }
    calls = []

    def line(timeout):
        assert 0 < timeout <= 0.3
        i = len(calls) - 1
        target = 125056 + sum(BALANCE_TAIL[:i])
        length = BALANCE_TAIL[i]
        state = "DONE" if i < 8 else "FAIL" if i == 8 else "SKIP"
        ready = target - 171 if i < 8 else 167173 if i == 8 else 0
        slack = str(target - ready) if ready else "NA"
        if i == 8:
            if fault == "timeout":
                raise TimeoutError()
            if fault == "slack":
                slack = "69"
            if fault == "mixed":
                i += 1
        return f"@ITRACE 1 17 {i} {state} {target} {length} {ready} {slack} 0 0 {(length + 32) * 2} 0"

    rx = SimpleNamespace(send=calls.append, line=line)
    for change in (
        {"raw": b"incomplete"},
        {"anchor": False},
        {"verified": True},
        {
            "receipt": "IQ8CHAIN 179456 step 25 ready 46416 63862 check 1 signature 1 bytes 1"
        },
    ):
        cli.read_trace(rx, {**item, **change}, BALANCE_TAIL)
    assert not calls
    cli.read_trace(rx, item, BALANCE_TAIL)
    assert item["verified"] is False and item["error"] == "missing signature"
    assert calls == [f"ITRACE {i}" for i in range(9 if fault else 16)]
    if fault:
        assert "trace" not in item and "trace_error" in item
    else:
        assert item["trace"][8]["slack"] == -69
        assert item["trace"][15]["slack"] is None
