"""Generated HE20 windows and a private process double. No MATLAB or radio."""

import json
import subprocess
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from uuid import UUID

import pytest
from test_iq_events import TAG, packet
from test_iq_he import _make

from csi_lab import iq_he_decoder as he
from csi_lab.store import digest, encode


def _trial(tmp_path, *, mixed=True, orders=("IQ", "QI")):
    root, _, receipt = _make(
        tmp_path,
        # Request two full windows from the legacy handoff generator. The
        # decoder only sees the verified IQ8 bytes and their ordered hashes.
        models=("C5", "S31"),
        orders=orders,
        reference_callback_us=283 if mixed else None,
    )
    receipt["decoder"] = "CSI Lab HE20 v1 / MATLAB 2025a WLAN Toolbox"
    obj = json.loads((root / "result.json").read_bytes())
    plan, shot = obj["plan"], obj["round"]
    if not mixed:
        del plan["tx_model"], plan["rx_models"]
        receipt["plan_hash"] = shot["plan_hash"] = he.fingerprint(plan)
    arm = {"round": shot}
    arm["archive_sha256"] = digest(encode(arm))
    run = {
        "run_id": str(UUID(shot["run_id"])),
        "recovery": {"anchor": arm},
        "snapshot": {
            "preflight": {"initial": {"plan": plan}},
            "lanes": [
                {"mac": mac, "model": model}
                for mac, model in zip(plan["rx"], he.receiver_models(plan), strict=True)
            ],
        },
    }
    parts = []
    for lane, mac in enumerate(plan["rx"], 1):
        raw = (root / f"{mac}.iq8").read_bytes()
        parts.append((raw, {"lane": lane, "sha256": he.digest(raw)}))
    return run, parts, receipt


@pytest.fixture
def trial(tmp_path, monkeypatch):
    # Only memoize identical windows within this test. Both orientations
    # are still scanned using the production detector on the first pass.
    monkeypatch.setattr(he, "_candidates", lru_cache(maxsize=2)(he._candidates))
    return _trial(tmp_path)


def test_private_command_and_recheck(tmp_path, monkeypatch, trial):
    run, parts, response = trial
    executable = tmp_path / "matlab.exe"
    executable.touch()
    paths = []

    def driver(cmd, **kwargs):
        assert cmd[0] == str(executable)
        assert cmd[-2:] == ["-batch", he._BATCH]
        assert kwargs["shell"] is False and kwargs["check"] is True
        assert kwargs["timeout"] == 180 and kwargs["cwd"] == he._SCRIPT.parent
        assert all(
            kwargs[k] == subprocess.DEVNULL for k in ("stdin", "stdout", "stderr")
        )
        folder = Path(kwargs["env"]["CSI_LAB_HE_EXCHANGE"])
        paths.append(folder)
        assert folder.exists() and str(folder) not in str(cmd)
        req = json.loads((folder / "request.json").read_bytes())
        assert req["detector"] == "dual_ltf" and req["tx_origin_us"] == 283
        for i, source in enumerate(req["receivers"]):
            assert len(source["candidates"]) == 5
            assert source["candidates"][0]["first"] == 3150  # out of slot
            path = folder / (source["mac"] + ".iq8")
            assert path == Path(source["path"]) and path.read_bytes() == parts[i][0]
        (folder / "response.json").write_text(encode(response), "utf8")

    monkeypatch.setattr(subprocess, "run", driver)
    proof = he.decode(executable, run, parts)
    assert len(paths) == 1 and not paths[0].exists()
    assert proof == he.verify_response(run, parts, response)
    assert proof["same_event_verified"] and proof["relative_fit_supported"]
    assert proof["alignment"]["fit"]["offset_samples"] == 13
    assert all(
        k not in encode(proof)
        for k in (TAG.hex(), "token_sha256", "mpdu_hex", ".iq8", str(tmp_path))
    )
    he.verify(run, parts, json.loads(encode(proof)))


def test_c5_pair_preserves_common_component_order(tmp_path):
    run, parts, receipt = _trial(tmp_path, mixed=False, orders=("QI", "QI"))
    proof = he.verify_response(run, parts, receipt)
    assert {r["order"] for r in proof["receivers"].values()} == {"QI"}
    assert proof["relative_fit_supported"]
    he.verify(run, parts, proof)


def test_no_inferred_alignment_without_markers(trial):
    run, parts, response = trial
    for rx in response["receivers"]:
        for i in (1, 3, 4):
            rx["rows"][i].update(stage="identity", frame="", quality=0)
    result = he.verify_response(run, parts, response)
    assert result["same_event_verified"] and not result["relative_fit_supported"]
    assert result["alignment"]["error"] == "MARKER_UNCONFIRMED"
    he.verify(run, parts, result)


def test_rejects_incomplete_or_foreign_results(trial):
    run, parts, receipt = trial
    src = run["snapshot"]["preflight"]["initial"]["plan"]["tx"]
    n = receipt["round_no"]
    for case in (
        "skip",
        "slot",
        "fcs",
        "repeat",
        "reverse",
        "order",
        "late",
        "weak",
        "wrong",
        "pair",
        "foreign",
        "tag",
    ):
        obj = deepcopy(receipt)
        rows = obj["receivers"][0]["rows"]
        target = rows[2]
        match case:
            case "skip":
                del rows[0]
            case "slot":
                target.update(frame=packet(src, n, 2, "D", 2))
            case "fcs":
                target["frame"] = target["frame"][:-8] + "00000000"
            case "repeat":
                target["frame"] = rows[1]["frame"]
            case "reverse":
                obj["receivers"].reverse()
            case "order":
                target["order"] = "QI"
            case "late":
                target["last"] += 3
            case "weak":
                target["quality"] = 0.79
            case "wrong":
                target.update(stage="format", frame="")
            case "pair":
                obj["plan_hash"] = "f" * 64
            case "foreign":
                obj["decoder"] = "/private/path/" + TAG.hex()
            case "tag":
                target["frame"] = packet(src, n + 1, 2, "D", 1)
        with pytest.raises(ValueError, match="^[A-Z_0-9]+$"):
            he.verify_response(run, parts, obj)


def test_recomputes_proof_instead_of_trusting_a_new_digest(trial):
    run, parts, receipt = trial
    valid = he.verify_response(run, parts, receipt)
    swapped = deepcopy(run)
    swapped["recovery"]["anchor"]["round"]["token_sha256"] = "7" * 64
    with pytest.raises(ValueError, match="INVALID_ROUND"):
        he.verify(swapped, parts, valid)
    for case in (
        "raw",
        "event",
        "fit",
        "claim",
        "extra",
        "hash",
        "order",
        "interval",
        "identity",
        "archive",
        "unknown",
        "reused",
    ):
        forged = deepcopy(valid)
        rx = next(iter(forged["receivers"].values()))
        frame = rx["decoded"]["D1"]
        match case:
            case "raw":
                rx["sha256"] = "f" * 64
            case "event":
                frame["mpdu_sha256"] = "0" * 64
            case "fit":
                forged["alignment"]["fit"]["offset_samples"] += 2
            case "claim":
                forged["same_event_verified"] = 1
            case "extra":
                forged["path"] = "private"
            case "hash":
                frame["slice_sha256"] = "1" * 64
            case "order":
                rx["order"] = "QI"
            case "interval":
                frame["first"] += 1
                frame["slice_sha256"] = he.digest(
                    parts[0][0][2 * frame["first"] : 2 * frame["end"]]
                )
            case "identity":
                forged["run_id"] = "f" * 32
            case "archive":
                forged["archive_sha256"] = "d" * 64
            case "unknown":
                rx["decoded"]["R"] = frame
            case "reused":
                rx["decoded"]["V"]["mpdu_sha256"] = frame["mpdu_sha256"]
        del forged["proof_sha256"]
        forged["proof_sha256"] = digest(encode(forged))
        with pytest.raises(ValueError):
            he.verify(run, parts, forged)
    with pytest.raises(ValueError):
        he.verify(run, parts[::-1], valid)
    with pytest.raises(ValueError):
        he.verify(run, [(parts[0][0][:-1], parts[0][1]), parts[1]], valid)


def test_private_failure_is_bounded_and_sanitized(tmp_path, monkeypatch, trial):
    run, parts, _ = trial
    binary = tmp_path / "matlab.exe"
    binary.touch()
    paths = []

    def fail(cmd, **kwargs):
        folder = Path(kwargs["env"]["CSI_LAB_HE_EXCHANGE"])
        paths.append(folder)
        match failure:
            case "timeout":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            case "io":
                raise OSError("private " + str(folder))
            case "exit":
                raise subprocess.CalledProcessError(1, cmd)
            case "duplicate":
                (folder / "response.json").write_text('{"a":1,"a":2}')
            case "large":
                (folder / "response.json").write_bytes(b" " * 2049)

    monkeypatch.setattr(he, "_LIMIT", 2048)
    monkeypatch.setattr(subprocess, "run", fail)
    for failure in ("timeout", "io", "exit", "duplicate", "large", "missing"):
        with pytest.raises(ValueError, match="^[A-Z_0-9]+$"):
            he.decode(binary, run, parts)
        assert not paths[-1].exists()
    with pytest.raises(ValueError, match="DECODER_UNAVAILABLE"):
        he.decode(Path("matlab.exe"), run, parts)
    assert len(paths) == 6
