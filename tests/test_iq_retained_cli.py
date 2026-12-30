"""End-to-end guard rails for the retained bench. No serial device access."""

import json

import pytest
from test_iq_anchor_cli import Wire, scheduled
from test_iq_retained import _saved

from tools.acceptance import iq_anchor as cli
from tools.acceptance import iq_events, iq_retained
from tools.acceptance.iq_build_bench import NO_ANNOUNCE, PRIORITY_TAIL
from tools.acceptance.iq_build_retained import REQUIRED


def _bench(tmp_path, *, omit=None):
    w = Wire()
    normal = scheduled(w, tmp_path)
    path = tmp_path / "c5-pair.json"
    pair = json.loads(path.read_text())
    pair.update(
        trace_plan=True,
        priority_plan=True,
        iram_drain=True,
        retained_bench=True,
        anchor_tail=PRIORITY_TAIL,
        anchor_ninth_pairs=8640,
    )
    pair["csi"]["commands"].append(NO_ANNOUNCE)
    pair["iq"]["commands"].extend(REQUIRED)
    if omit:
        if omit in pair:
            del pair[omit]
        else:
            pair["iq"]["commands"].remove(omit)
    path.write_text(json.dumps(pair))
    plan = cli.layout(w, normal["tx"], normal["rx"], tmp_path, (2000, 4500))
    return w, plan


@pytest.mark.parametrize("omit", [*REQUIRED, "retained_bench", "iram_drain"])
def test_inconsistent_manifest(tmp_path, omit):
    with pytest.raises(ValueError):
        _bench(tmp_path, omit=omit)


def test_reserved_profile_and_explicit_release_are_both_required(tmp_path):
    w, plan = _bench(tmp_path)
    assert plan["retained_bench"] is True
    ticket = cli.fingerprint(cli.preflight(w, plan))
    out = tmp_path / "r"
    with pytest.raises(PermissionError, match="release-saved"):
        cli.execute(w, plan, ticket, out)
    normal = dict(plan)
    del normal["retained_bench"]
    with pytest.raises(PermissionError, match="release-saved"):
        cli.execute(w, normal, ticket, out, release_saved=True)
    with pytest.raises(PermissionError, match="计划"):
        cli.execute(w, normal, ticket, out)
    assert not out.exists()


@pytest.mark.parametrize(
    "fault", ["", "ack", "ack2", "stopped", "second", "disk", "exception"]
)
def test_save_all_before_releasing_any_then_recover(tmp_path, monkeypatch, fault):
    w, plan = _bench(tmp_path)
    ticket = cli.fingerprint(cli.preflight(w, plan))
    dest = tmp_path / "r"
    log = []

    def runner(tx, receivers, **kwargs):
        assert all(isinstance(x, iq_retained.HostEndpoint) for x in receivers)
        if fault == "exception":
            raise OSError("link lost")
        return {
            "sent": True,
            "round_no": kwargs["round_no"],
            "stop_unconfirmed": fault == "stopped",
            "receivers": {m: {"verified": True, "raw": m.encode()} for m in plan["rx"]},
        }

    def verify(ep, path, outcome):
        assert all(
            (path / (mac + ".iq8")).read_bytes() == mac.encode() for mac in plan["rx"]
        )
        log.append("check")
        if ep.identity.mac == plan["rx"][1] and fault == "second":
            raise ValueError
        return {"released": False}

    def confirm(ep, path, outcome):
        log.append("release")
        assert (path / "before-release.json").exists()
        if fault == "ack" or fault == "ack2" and ep.identity.mac == plan["rx"][1]:
            raise iq_retained.ReleaseUncertain
        return {"released": True}

    monkeypatch.setattr(iq_retained, "verify", verify)
    monkeypatch.setattr(iq_retained, "confirm_saved", confirm)
    save = cli.save

    def write(path, raw):
        if fault == "disk" and path.name == "before-release.json":
            raise OSError
        save(path, raw)

    monkeypatch.setattr(cli, "save", write)

    def run():
        return cli.execute(w, plan, ticket, dest, runner=runner, release_saved=True)

    if fault == "exception":
        with pytest.raises(OSError):
            run()
        r = json.loads((dest / "result.json").read_text(encoding="utf-8"))
    else:
        r = run()
    assert r["restored"] is (not fault)
    assert all(w.ports[m].running == ("iq" if fault else "csi") for m in plan["rx"])
    if fault:
        assert r["recovery_deferred"]
        assert log.count("release") == {"ack": 1, "ack2": 2}.get(fault, 0)
        if fault == "ack2":
            a, b = plan["rx"]
            assert r["retention"][a]["released"] and not r["retention"][b]["released"]
        if fault.startswith("ack"):
            assert r["error"] == "RELEASE_UNCONFIRMED"
    else:
        assert log == ["check", "check", "release", "release"]
        assert all(v["released"] for v in r["retention"].values())


def test_saved_and_released_evidence_is_bound_to_bytes_and_reservation(tmp_path):
    board, outcome, _ = _saved(tmp_path)
    report = {
        "storage_confirmed": True,
        "recovery_deferred": True,
        "round": outcome,
        "before": {},
        "plan": {},
        "switch": {},
        "run_id": "test",
    }
    cli._finish_retained([board.ep], tmp_path, report)
    assert board.calls.count("IHFREE") == 1 and not board.held
    assert not report.get("recovery_deferred")
    iq_events._check_release(report, tmp_path, board.mac, board.raw)
    with pytest.raises(ValueError):
        iq_events._check_release(
            {**report, "run_id": "wrong"}, tmp_path, board.mac, board.raw
        )
    report["retention"][board.mac]["blocks"][0]["bytes"] = 2
    with pytest.raises(ValueError):
        iq_events._check_release(report, tmp_path, board.mac, board.raw)


def test_unverified_held_data_blocks_restore(tmp_path):
    board, outcome, item = _saved(tmp_path)
    item["verified"] = False
    report = {"recovery_deferred": True, "round": outcome}
    cli._finish_retained([board.ep], tmp_path, report)
    assert report["recovery_deferred"] and board.held
    assert "IHFREE" not in board.calls
    assert report["error"] == "RETENTION_NOT_CONFIRMED"
