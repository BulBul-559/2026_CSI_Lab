"""Private, offline diagnostic handoff. No MATLAB or serial device required."""

import json
import zlib
from copy import deepcopy

import pytest
from test_iq_events import TAG, packet
from test_iq_he import _json, _make

from tools.acceptance import iq_he, iq_partial


def _failed(tmp_path, shift=0):
    base, _, reply = _make(
        tmp_path,
        shift,
        models=("C5", "S31"),
        orders=("QI", "IQ"),
        reference_callback_us=1875,
    )
    x = tmp_path / "isolated"
    path = base / "result.json"
    record = iq_he._read(path)
    r = record["round"]
    n = r["round_no"]
    r.update(
        error="private notes",
        tx_status=f"@ISTAT {n} failed 4 4 5 TIMEOUT home",
        times=[],
        failed_times=[
            f"@ITIME {n} 0 R 0 0 0 0 1875 1",
            f"@ITIME {n} 1 A 0 1 52875 52880 53177 1",
            f"@ITIME {n} 2 D 1 2 53875 53879 54136 1",
            f"@ITIME {n} 3 V 0 3 55375 55379 56230 1",
        ],
        trigger_verified=False,
    )
    for rx in reply["receivers"]:
        # The final preamble is not an identified B. It was never submitted.
        rx["rows"][-1].update(stage="format", frame="", quality=0, last=0)
    _json(path, record)
    return base, x, reply


def test_out_of_slot_is_diagnostic_only_and_isolated(tmp_path, capsys):
    base, x, reply = _failed(tmp_path, -10000)
    prior = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    assert iq_partial.main([str(base), "--prepare", str(x)]) == 0
    assert json.loads(capsys.readouterr().out)["candidate_counts"] == [5, 5]
    request = iq_he._read(x / "request.json")
    assert TAG.hex() not in json.dumps(request)
    assert "detector" not in request
    _json(x / "response.json", reply)
    assert iq_partial.main([str(base), "--inspect", str(x)]) == 0
    out = capsys.readouterr().out
    result = json.loads(out)
    assert result["scope"] == "failed-round-diagnostic-only"
    assert result["failure_stage"] == "V" and result["failure_reason"] == "TIMEOUT"
    for i, rx in enumerate(result["receivers"]):
        assert rx["order"] == ("QI", "IQ")[i]
        assert [row["label"] for row in rx["frames"]] == ["A", "D1", "V"]
        assert not rx["missing"]
        target = rx["frames"][1]
        assert target["nominal_us"] == 2000 and target["first"] == 30000 + 13 * i
        assert target["outside_slot"] and target["delta_us"] == (-10000 + 13 * i) / 20
    for secret in [
        TAG.hex(),
        request["tx"],
        request["run_id"],
        tmp_path.name,
        "private notes",
        "same_event_verified",
        "aligned",
        "mpdu",
    ]:
        assert secret not in out
    with pytest.raises(ValueError):
        iq_he.verify(base, x)
    assert {p.name for p in x.iterdir()} == {"request.json", "response.json"}
    assert prior == {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}


def test_explicit_dual_ltf_preparation_and_automatic_recheck(tmp_path, capsys):
    base, x, reply = _failed(tmp_path)
    assert (
        iq_partial.main([str(base), "--prepare", str(x), "--detector", "dual_ltf"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["detector"] == "dual_ltf"
    request = iq_he._read(x / "request.json")
    assert request["detector"] == "dual_ltf"
    for source in request["receivers"]:
        raw = (base / (source["mac"] + ".iq8")).read_bytes()
        assert source["candidates"] == iq_he._candidates(raw, detector="dual_ltf")
    _json(x / "response.json", reply)
    with pytest.raises(SystemExit):
        iq_partial.main([str(base), "--inspect", str(x), "--detector", "dual_ltf"])
    assert iq_partial.main([str(base), "--inspect", str(x)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["detector"] == "dual_ltf"
    assert [len(row["frames"]) for row in result["receivers"]] == [3, 3]
    _json(x / "request.json", {**request, "detector": "unknown"})
    with pytest.raises(ValueError, match="UNKNOWN_DETECTOR"):
        iq_partial.inspect(base, x)


def test_reject_non_failure_storage_or_unbound_prefix(tmp_path):
    base, x, _ = _failed(tmp_path)
    with pytest.raises(ValueError):
        iq_partial.prepare(base, base / "decoder")
    assert not (base / "decoder").exists()
    path = base / "result.json"
    original = iq_he._read(path)
    for mode in (
        "tx",
        "boot",
        "recovery",
        "prefix",
        "partial",
        "storage",
        "plan",
        "success",
        "token",
    ):
        rec = deepcopy(original)
        r = rec["round"]
        mac = rec["plan"]["rx"][0]
        if mode == "tx":
            r["tx_status"] = r["tx_status"].replace("failed", "done")
        elif mode == "boot":
            r["members"][mac] = "0" * 16
        elif mode == "recovery":
            rec["restored"] = False
        elif mode == "prefix":
            r["failed_times"][-1] = r["failed_times"][-1].replace("55375", "53500")
        elif mode == "partial":
            r["failed_times"].pop()
        elif mode == "storage":
            rec["storage_confirmed"] = False
        elif mode == "plan":
            rec["plan"]["rx_lead_us"] = 500
        elif mode == "success":
            r["trigger_verified"] = True
        else:
            r["token_sha256"] = "invalid"
        _json(path, rec)
        with pytest.raises(ValueError):
            iq_partial.prepare(base, x)
        assert not x.exists()
    _json(path, original)
    first = next(base.glob("*.iq8"))
    first.write_bytes(first.read_bytes()[:-1])
    with pytest.raises(ValueError):
        iq_partial.prepare(base, x)
    assert not x.exists()


def test_matlab_binding_fcs_round_tag_and_absent_frames(tmp_path, monkeypatch, capsys):
    base, x, reply = _failed(tmp_path)
    iq_partial.prepare(base, x)
    with pytest.raises(FileExistsError):
        iq_partial.prepare(base, x)
    request = iq_he._read(x / "request.json")
    # Use the actual detected lists for repeated negative checks.
    candidates = {rx["sha256"]: rx["candidates"] for rx in request["receivers"]}
    monkeypatch.setattr(iq_he, "_candidates", lambda raw: candidates[iq_he.digest(raw)])
    for mode in (
        "round",
        "tag",
        "changed_result",
        "fcs",
        "outside",
        "repeated",
        "dropped",
        "hash",
        "endpoint",
        "quality",
        "order",
    ):
        edited = deepcopy(reply)
        source = edited["receivers"][0]
        rows = source["rows"]
        target = rows[2]
        if mode == "round":
            target["frame"] = packet(request["tx"], reply["round_no"] + 1, 2, "D", 1)
        elif mode == "tag":
            # A valid FCS alone cannot bind a frame to this run.
            payload = bytearray.fromhex(target["frame"][:-8])
            payload[-1] ^= 1
            target["frame"] = (
                payload + zlib.crc32(payload).to_bytes(4, "little")
            ).hex()
        elif mode == "changed_result":
            record = iq_he._read(base / "result.json")
            record["round"]["token_sha256"] = "f" * 64
            _json(base / "result.json", record)
        elif mode == "fcs":
            target["frame"] = target["frame"][:-8] + "00000000"
        elif mode == "outside":
            target["frame"] = packet(request["tx"], reply["round_no"], 4, "B", 0)
        elif mode == "repeated":
            target["frame"] = rows[1]["frame"]
        elif mode == "dropped":
            rows.pop()
        elif mode == "hash":
            source["sha256"] = "f" * 64
        elif mode == "endpoint":
            target["last"] = target["first"] + 4
        elif mode == "quality":
            target["quality"] = 0.79
        else:
            target["order"] = "IQ"
        _json(x / "response.json", edited)
        with pytest.raises(ValueError):
            iq_partial.inspect(base, x)
        if mode == "changed_result":
            record["round"]["token_sha256"] = iq_he.digest(TAG)
            _json(base / "result.json", record)
    target = reply["receivers"][1]["rows"][2]
    target.update(stage="format", frame="", quality=0, last=0)
    _json(x / "response.json", reply)
    result = iq_partial.inspect(base, x)
    assert result["receivers"][1]["missing"] == ["D1"]
    assert all(not f["outside_slot"] for f in result["receivers"][0]["frames"])
    _json(x / "request.json", {**request, "purpose": "SECRET"})
    with pytest.raises(SystemExit):
        iq_partial.main([str(base), "--inspect", str(x)])
    err = capsys.readouterr().err
    assert "SECRET" not in err and TAG.hex() not in err and tmp_path.name not in err
    assert {p.name for p in x.iterdir()} == {"request.json", "response.json"}
