"""CLI binding checks for recovery of a frozen C5. No serial hardware."""

import json

import pytest
from test_iq_retained_cli import _bench
from test_iq_retained_read import _case

from tools.acceptance import iq_anchor, iq_salvage

EPOCH = "local-test-epoch"


def test_salvage_with_interrupted_original_and_two_damaged_read_attempts(tmp_path):
    ep, result, dest = _case(tmp_path)
    board = ep.wire
    mac = ep.identity.mac
    local, plan = _bench(tmp_path)
    path = tmp_path / "c5-pair.json"
    pair = json.loads(path.read_bytes())
    pair["iq"]["commands"].append("ERR IHGET")
    path.write_text(json.dumps(pair))
    local.boards[mac].serial = "RECOVERY-UART"
    result["guard_epoch_sha256"] = iq_anchor.fingerprint(EPOCH)
    assert iq_anchor.fingerprint(plan) == iq_anchor.fingerprint(result["plan"])
    trial = tmp_path / "interrupted"
    trial.mkdir()
    initial = {
        key: result[key] for key in ("plan", "before", "run_id", "guard_epoch_sha256")
    }
    (trial / "reservation.json").write_text(json.dumps(initial))
    (trial / "result.json").write_text(json.dumps(result))
    (trial / f"{mac}.partial").write_bytes(board.raw[:83])
    saved = {p.name: p.read_bytes() for p in trial.iterdir()}
    board.close = lambda: None
    board.state = "PARTIAL"
    board.fault = "repair"
    board.target = 87

    def opened(port, speed):
        assert port == mac and speed == 4_000_000
        return board

    local.open = opened
    args = local, trial, tmp_path, mac, EPOCH
    ticket = iq_salvage.read_frozen(*args)
    assert board.calls == ["MINFO", "IHOLD"]
    evidence = iq_salvage.read_frozen(*args, ticket=ticket, dest=dest)
    assert evidence["released"] is False
    assert board.indices == [*range(88), 87, 87]
    assert set(board.calls) == {"MINFO", "IHOLD", "IHGET"}
    assert (dest / "retained.iq8").read_bytes() == board.raw
    assert saved == {p.name: p.read_bytes() for p in trial.iterdir()}


def fixture(tmp_path):
    local, plan = _bench(tmp_path)
    pair_path = tmp_path / "c5-pair.json"
    pair = json.loads(pair_path.read_bytes())
    pair["iq"]["commands"].append("ERR IHGET")
    pair_path.write_text(json.dumps(pair))
    trial = tmp_path / "trial"
    mac = plan["rx"][0]
    local.boards[mac].serial = "TEST-UART"
    ticket = iq_anchor.scoped_ticket(EPOCH, iq_anchor.preflight(local, plan))

    def capture(tx, receivers, **kw):
        return {
            "run_id": kw["run_id"],
            "plan_hash": kw["plan_hash"],
            "round_no": kw["round_no"],
            "members": {r.identity.mac: r.identity.boot for r in [tx, *receivers]},
            "sent": True,
            "receivers": {
                r.identity.mac: {"anchor": True, "verified": False, "raw": b"short"}
                for r in receivers
            },
        }

    # No real held buffer here. Keep this synthetic capture from restoring.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(iq_anchor, "_finish_retained", lambda *args, **kwargs: None)
        report = iq_anchor.execute(
            local, plan, ticket, trial, epoch=EPOCH, runner=capture, release_saved=True
        )
    assert report["recovery_deferred"] and not report["restored"]
    local.history.clear()
    local.messages.clear()
    return local, trial, tmp_path, mac, EPOCH


@pytest.mark.parametrize(
    "fault",
    [
        "new_boot",
        "swapped",
        "tx",
        "not_deferred",
        "image",
        "ack",
        "plan",
        "wrong_trial",
        "unknown_stop",
        "epoch",
        "restored",
        "no_reader",
        "wrong_mac",
        "other_receiver",
        "target",
    ],
)
def test_refuse_before_open(tmp_path, fault):
    local, trial, reports, mac, epoch = fixture(tmp_path)
    path = trial / "result.json"
    row = json.loads(path.read_bytes())
    if fault == "new_boot":
        row["round"]["members"][mac] = "a" * 16
    elif fault == "swapped":
        local.boards[mac].bridge = True
    elif fault == "tx":
        mac = row["plan"]["tx"]
    elif fault == "not_deferred":
        row.pop("recovery_deferred")
    elif fault == "image":
        row["switch"][mac]["observed"]["running_elf"] = "9" * 64
    elif fault == "ack":
        row["retention"] = {mac: {"released": True}}
    elif fault == "plan":
        row["round"]["plan_hash"] = "b" * 64
    elif fault == "wrong_trial":
        row["round"]["run_id"] = "other"
    elif fault == "unknown_stop":
        row["round"]["stop_unconfirmed"] = True
    elif fault == "epoch":
        epoch = "new"
    elif fault == "restored":
        row["restored"] = True
    elif fault == "no_reader":
        pair = reports / "c5-pair.json"
        pair.write_text(pair.read_text().replace("ERR IHGET", "old"))
    elif fault == "wrong_mac":
        row["switch"][mac]["observed"]["mac"] = row["plan"]["tx"]
    elif fault == "other_receiver":
        row["round"]["members"][row["plan"]["rx"][1]] = "e" * 16
    elif fault == "target":
        row["switch"][mac]["target"]["target"] = "csi"
    path.write_text(json.dumps(row))
    local.open = lambda *a: pytest.fail("must fail before UART")
    with pytest.raises(ValueError):
        iq_salvage.read_frozen(local, trial, reports, mac, epoch)
    assert not local.history and not local.messages


def test_only_reads_after_exact_probe_and_independent_destination(
    tmp_path, monkeypatch
):
    args = fixture(tmp_path)
    local, trial, _, mac, _ = args
    observations = []
    status = {"round": 3}
    saved = {p.name: p.read_bytes() for p in trial.iterdir()}

    def probe(ep, report):
        observations.append("probe")
        assert ep.identity.mac == mac and ep.identity.running == "iq"
        return status

    def recover(ep, report, dest, *, allowed):
        assert ep.identity.mac == mac and allowed()
        observations.append("recover")
        return {"released": False}

    monkeypatch.setattr(iq_salvage.iq_retained_read, "probe", probe)
    monkeypatch.setattr(iq_salvage.iq_retained_read, "recover", recover)
    ticket = iq_salvage.read_frozen(*args)
    with pytest.raises(ValueError):
        iq_salvage.read_frozen(*args, ticket=ticket)
    for dest in (trial / "new", tmp_path):
        with pytest.raises(ValueError):
            iq_salvage.read_frozen(*args, ticket=ticket, dest=dest)
    assert observations == ["probe"]
    dest = tmp_path / "recovered"
    status["round"] += 1
    with pytest.raises(PermissionError):
        iq_salvage.read_frozen(*args, ticket=ticket, dest=dest)
    status["round"] -= 1
    assert iq_salvage.read_frozen(*args, ticket=ticket, dest=dest) == {
        "released": False
    }
    assert observations == ["probe", "probe", "probe", "recover"]
    assert not local.history and not local.messages
    assert saved == {p.name: p.read_bytes() for p in trial.iterdir()}


def test_cli_does_not_open_on_missing_ticket_or_destination(tmp_path):
    args = [
        "missing.json",
        str(tmp_path),
        "--rx",
        "abc",
        "--reports",
        str(tmp_path),
        "--epoch",
        EPOCH,
    ]
    for tail in ([], ["--read", "x"], ["--preflight", "--out", str(tmp_path)]):
        with pytest.raises(SystemExit) as exc:
            iq_salvage.main([*args, *tail])
        assert exc.value.code == 2
