"""IQB1 trial H5 checks use the same synthetic UART and mode switch as the bench."""

import json
from pathlib import Path

import h5py
import pytest
from test_iq_capture import lab as lab_fixture
from test_iq_uart_blocks import Snapshot, args_for

from csi_lab.hardware.iq_uart_blocks import PAIRS, SHORT_PAIRS, SIZE
from csi_lab.signal import iq_replay
from csi_lab.signal.iq_h5 import read_capture
from tools.acceptance import iq_blocks_h5 as cli
from tools.acceptance import iq_uart_blocks

lab = lab_fixture


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_short_bench_replays_verified_bytes_and_rejects_mismatched_proof(
    lab, tmp_path, monkeypatch
):
    args = args_for(lab, tmp_path, monkeypatch, dual=True)
    sim = Snapshot(lab, short=True)
    sim.glitches = {(21, 1): 256}
    sim.attach(monkeypatch)
    out = tmp_path / "short"
    assert (
        iq_uart_blocks.main(
            [
                *args,
                "--pairs",
                str(SHORT_PAIRS),
                "--epoch",
                tmp_path.name,
                "--execute",
                lab.device.boot,
                "--out",
                str(out),
            ]
        )
        == 0
    )
    assert sim.cmds["QBCAP"] == sim.cmds["QBSAVE"] == 1
    assert sim.blocks[21] == 2
    path = tmp_path / "short.h5"
    result = cli.archive(out, write=path)
    assert result["bytes"] == SHORT_PAIRS * 2
    assert cli.archive(out, verify=path) == result
    (segment,) = iq_replay.describe(path)["segments"]
    assert segment["sample_count"] == SHORT_PAIRS
    assert segment["duration_ms"] == pytest.approx(8.9728)
    original = {p: p.read_bytes() for p in out.glob("*.json")}
    for key, delta in (
        ("plan", {"short_blocks": False}),
        ("plan", {"s31_core_reset": False}),
        ("plan", {"csi_elf": "f" * 64}),
        ("plan", {"sample_count": PAIRS}),
        ("capture", {"challenge": "deadbeef"}),
        ("capture", {"tag": "f" * 32}),
        ("capture", {"identity_confirmed": False}),
        ("capture", {"block_count": 1008}),
        ("capture", {"release_requested": False}),
    ):
        _update(out, lambda r, k=key, d=delta: r[k].update(d))
        with pytest.raises(ValueError):
            cli.archive(out)
        for file, data in original.items():
            file.write_bytes(data)


@pytest.fixture
def trial(lab, tmp_path, monkeypatch):
    args = args_for(lab, tmp_path, monkeypatch)
    sim = Snapshot(lab)
    sim.glitches = {(465, 1): 102, (730, 1): 237}
    sim.attach(monkeypatch)
    out = tmp_path / "trial-01"
    assert (
        iq_uart_blocks.main(
            [
                *args,
                "--epoch",
                tmp_path.name,
                "--execute",
                lab.device.boot,
                "--out",
                str(out),
            ]
        )
        == 0
    )
    return out


def _update(trial: Path, change, *, both=True):
    for name in ("result.json", "before-recovery.json") if both else ("result.json",):
        path = trial / name
        record = json.loads(path.read_bytes())
        change(record)
        path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_memory_disk_and_recovery_failure_are_separate(trial, tmp_path, capsys):
    assert cli.archive(trial)["trial_success"]
    assert not list(trial.glob("*.h5"))

    def interrupted(record):
        record.update(success=False, restored=False, error="MODE_UNSUPPORTED")
        record.pop("after")
        record["recovery"].update(status="isolated", error="MODE_UNSUPPORTED")

    _update(trial, interrupted, both=False)
    capsys.readouterr()
    path = tmp_path / "test.h5"
    assert cli.main([str(trial), "--write", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["h5_roundtrip"] and result["bytes"] == SIZE
    assert result["trial_error"] == "MODE_UNSUPPORTED"
    assert not result["trial_success"] and not result["auto_restored"]
    raw, meta = read_capture(path)
    assert raw == (trial / "capture.iq8").read_bytes()
    assert meta["order"] == "QI" and not meta["order_verified"]
    assert meta["valid_range"] == [0, PAIRS] and meta["gaps"] == []
    assert meta["wire"]["capture"]["retry_indices"] == [465, 730]
    assert meta["reviews"] == [] and meta["review_status"] == "unreviewed"
    assert cli.archive(trial, verify=path) == result
    with pytest.raises(FileExistsError):
        cli.archive(trial, write=path)
    with h5py.File(path, "r+") as h:
        group = h[
            f"packages/{meta['package_id']}/items/{meta['item_id']}/rounds/1/segments"
        ]
        group[meta["segment_id"] + "/raw"][PAIRS - 1, 1] = 33
    with pytest.raises(ValueError, match="摘要"):
        cli.archive(trial, verify=path)


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_missing_and_inconsistent_evidence(trial, tmp_path):
    out = tmp_path / "test.h5"
    before = (trial / "before-recovery.json").read_bytes()
    result = (trial / "result.json").read_bytes()
    for key, value in (
        ("verified", False),
        ("released", False),
        ("abandoned", True),
        ("file", "../other.iq8"),
        ("confirmed_bytes", SIZE - 1),
        ("boot", "0000000000000000"),
        ("sha256", "0" * 64),
        ("receipt", "DATA 8257536 00000000 4096 1 412774 8255490"),
    ):
        _update(trial, lambda r, k=key, v=value: r["capture"].update({k: v}))
        with pytest.raises(ValueError):
            cli.archive(trial, write=out)
        assert not out.exists()
        (trial / "before-recovery.json").write_bytes(before)
        (trial / "result.json").write_bytes(result)
    _update(trial, lambda r: r["plan"].update(order="IQ"), both=False)
    with pytest.raises(ValueError, match="证据不一致"):
        cli.archive(trial, write=out)
    (trial / "result.json").write_bytes(result)
    with (trial / "capture.iq8").open("r+b") as raw:
        raw.truncate(SIZE - 1)
    with pytest.raises(ValueError, match="字节数"):
        cli.archive(trial, write=out)
    assert not out.exists()
