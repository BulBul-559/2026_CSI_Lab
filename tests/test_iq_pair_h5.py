"""Dual-C5 bench export, with synthetic IQ8 captures and independent decoder doubles."""

import json

import h5py
import pytest
from test_iq_events import TAG
from test_iq_he import _json, _make

from csi_lab.signal.iq_h5 import read_package, write_package
from tools.acceptance import iq_he, iq_pair_h5
from tools.acceptance.iq_anchor import fingerprint


def test_original_bytes_timing_and_private_metadata(tmp_path, capsys):
    directory, exchange, response = _make(tmp_path)
    response["decoder"] = f"{tmp_path}/private-tool"
    _json(exchange / "response.json", response)
    proof = iq_he.verify(directory, exchange)
    sources = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}
    path = tmp_path / "pair.h5"
    command = [str(directory), str(exchange)]
    assert iq_pair_h5.main(command + ["--write", str(path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["samples_per_receiver"] == [163840, 163840]
    assert summary["readback_verified"] and summary["relative_fit_supported"]
    assert iq_pair_h5.main(command + ["--verify", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == summary
    with pytest.raises(FileExistsError):
        iq_pair_h5.archive(directory, exchange, write=path)
    assert all(f.read_bytes() == data for f, data in sources.items())

    manifest, parts = read_package(path)
    assert manifest["purpose"] == "research"
    assert manifest["state"] == "unreviewed"
    assert manifest["reviews"] == []
    assert manifest["plan_hash"] == fingerprint(manifest["plan"])
    assert manifest["verification"]["audit_sha256"] == fingerprint(proof)
    assert manifest["verification"]["decode_sha256"] == proof["decode_sha256"]
    assert manifest["trigger_verified"] and manifest["same_event_verified"]
    assert (
        not manifest["sample_sync_verified"] and not manifest["absolute_time_verified"]
    )
    assert manifest["alignment"] == proof["alignment"]
    rid = str(response["round_no"])
    events = manifest["events"][rid]
    assert [e["event_id"] for e in events] == ["R", "A", "D1", "V", "B"]
    assert events[0]["received"] == {}
    assert events[2]["scheduled_us"] == 52000
    rx = manifest["plan"]["rx"]
    assert len(parts) == 2
    for raw, meta in parts:
        mac = meta["item_id"]
        assert raw == (directory / f"{mac}.iq8").read_bytes()
        assert meta["order"] == ("QI" if rx.index(mac) else "IQ")
        assert not meta["order_verified"] and meta["actual_rate_hz"] is None
        assert meta["valid_range"] == [0, 163840] and meta["gaps"] == []
        assert meta["crc32_scope"] == "whole_segment"
        assert meta["trigger"]["proxy_delay_us"] == 50000
        assert not meta["trigger"]["proxy_calibrated"]
        assert manifest["quality"][rid][mac]["algorithm"]
        assert (
            events[2]["received"][mac]["first"]
            == proof["receivers"][mac]["decoded"]["D1"]["first"]
        )

    frame = response["receivers"][0]["rows"][1]["frame"]
    for private in (
        frame,
        TAG.hex(),
        "mpdu",
        "token",
        "private-tool",
        tmp_path.name,
        "receipt",
    ):
        assert private.encode() not in path.read_bytes()
        assert private not in json.dumps(summary)


def test_target_confirmation_does_not_imply_marker_fit(tmp_path):
    base, exchange, reply = _make(tmp_path)
    reply["receivers"][0]["rows"][1].update(stage="non_he", frame="", quality=0, last=0)
    _json(exchange / "response.json", reply)
    assert iq_he.verify(base, exchange)["same_event_verified"]
    path = tmp_path / "event_only.h5"
    report = iq_pair_h5.archive(base, exchange, write=path)
    assert report["same_event_verified"] and not report["relative_fit_supported"]
    assert report["common_samples"] is None
    manifest, _ = read_package(path)
    assert manifest["alignment"]["error"] == "MARKER_UNCONFIRMED"
    assert "reference_common_interval" not in manifest["alignment"]


def test_out_of_slot_never_published_even_with_forged_audit(tmp_path):
    base, exchange, _ = _make(tmp_path, shift=-10000)
    proof = iq_he.verify(base, exchange)
    path = tmp_path / "bad.h5"
    with pytest.raises(ValueError, match="SAME_EVENT_NOT_VERIFIED"):
        iq_pair_h5.archive(base, exchange, write=path)
    proof.update(same_event_verified=True, errors=[])
    _json(exchange / "audit.json", proof)
    with pytest.raises(ValueError, match="AUDIT_CHANGED"):
        iq_pair_h5.archive(base, exchange, write=path)
    assert not path.exists()


@pytest.mark.parametrize(
    "name", ["request", "response", "evidence", "audit", "raw", "reservation"]
)
def test_changed_private_input_blocks_export(tmp_path, name):
    base, exchange, reply = _make(tmp_path)
    iq_he.verify(base, exchange)
    if name == "raw":
        file = base / (reply["receivers"][0]["mac"] + ".iq8")
        raw = file.read_bytes()
        file.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    else:
        file = (base if name == "reservation" else exchange) / f"{name}.json"
        obj = json.loads(file.read_bytes())
        if name == "response":
            obj["receivers"][0]["rows"][1]["quality"] = 0.99
        elif name == "evidence":
            obj["decoder"] = "different"
        elif name == "audit":
            obj["alignment"]["fit"]["offset_samples"] += 1
        elif name == "request":
            obj["receivers"][1]["candidates"].pop()
        else:
            obj["plan"]["rate_hz"] = 123
        _json(file, obj)
    path = tmp_path / "invalid.h5"
    with pytest.raises(ValueError):
        iq_pair_h5.archive(base, exchange, write=path)
    assert not path.exists()


def test_does_not_create_missing_audit_or_log_private_paths(tmp_path, capsys):
    base, exchange, _ = _make(tmp_path)
    with pytest.raises(SystemExit) as err:
        iq_pair_h5.main([str(base), str(exchange)])
    assert err.value.code == 2
    assert tmp_path.name not in capsys.readouterr().err
    assert not (exchange / "audit.json").exists()
    assert not (exchange / "evidence.json").exists()


def test_readback_rejects_both_modified_evidence_and_sample_damage(tmp_path):
    base, exchange, _ = _make(tmp_path)
    iq_he.verify(base, exchange)
    path = tmp_path / "good.h5"
    assert iq_pair_h5.archive(base, exchange) == iq_pair_h5.archive(
        base, exchange, write=path
    )
    manifest, parts = read_package(path)
    manifest["sample_sync_verified"] = True
    forged = tmp_path / "overclaim.h5"
    write_package(forged, manifest, parts)
    with pytest.raises(ValueError, match="H5_MISMATCH"):
        iq_pair_h5.archive(base, exchange, verify=forged)
    meta = parts[0][1]
    with h5py.File(path, "r+") as h5:
        samples = h5[
            f"packages/{manifest['package_id']}/items/{meta['item_id']}/rounds/{meta['round_id']}/segments/1/raw"
        ]
        samples[4, 1] ^= 1
    with pytest.raises(ValueError):
        iq_pair_h5.archive(base, exchange, verify=path)
