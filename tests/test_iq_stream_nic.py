"""Windows counter checks with no powershell, interface or board access."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from tools.acceptance import iq_stream_bench as bench
from tools.acceptance import iq_stream_nic as nic

NIC = "020000001123"
DATA = {
    "mac": NIC,
    "ip": "169.254.195.89",
    "guid": "{7dc38029-69c1-4b84-9bfe-55da8e704257}",
    "index": 9,
    "speed": 1_000_000_000,
    "values": [102, 4, 0],
}


@pytest.mark.parametrize(
    "change",
    [
        {"mac": "020000001124"},
        {"ip": "169.254.195.90"},
        {"speed": 100_000_000},
        {"guid": "0" * 32},
        {"index": 0},
        {"values": [102, False, 0]},
        {"values": [102, -1, 0]},
        {"values": [102, 0]},
    ],
)
def test_counter_source(monkeypatch, change):
    monkeypatch.setattr(nic, "_read", lambda: DATA | change)
    with pytest.raises(ValueError):
        nic.counters(NIC)


@pytest.mark.parametrize(
    "change",
    [{"guid": "1" * 32}, {"index": 10}, {"values": [103, 2, 0]}],
)
def test_unrelated_or_reset_counters_are_not_saved(tmp_path, monkeypatch, change):
    monkeypatch.setattr(nic, "_read", lambda: DATA)
    start = nic.counters(NIC)
    monkeypatch.setattr(nic, "_read", lambda: DATA | change)
    with pytest.raises(ValueError):
        nic.save(tmp_path, 42, start, nic.counters(NIC))
    assert not (tmp_path / "nic.json").exists()
    assert json.loads((tmp_path / "nic-unavailable.json").read_bytes()) == {
        "run_epoch": 42,
        "reason": "counter_decreased" if "values" in change else "adapter_changed",
    }


@pytest.mark.parametrize("after_error", [True, False])
def test_opt_in_cli_binds_counter_scope_to_verified_stream(
    tmp_path, monkeypatch, after_error
):
    out = tmp_path / "trial"
    bindings = tmp_path / "bindings.json"
    bindings.write_bytes(b"{}")
    order = []
    monkeypatch.setattr(
        bench,
        "Enrollment",
        SimpleNamespace(model_validate_json=lambda _: SimpleNamespace(devices=[])),
    )
    monkeypatch.setattr(bench, "LocalModes", lambda _: None)
    monkeypatch.setattr(bench, "PortGuard", lambda _: nullcontext())
    monkeypatch.setattr(bench, "dual_plan", lambda *a, **kw: {})

    def run(*args, **kwargs):
        order.append("capture_and_restore")
        (out / "stream").mkdir(parents=True)
        (out / "stream/status.json").touch()
        return {"success": True, "restored": True, "stream": {"complete": True}}

    def reading():
        order.append("read")
        if len(order) == 1:
            return DATA
        if after_error:
            raise OSError("counters unavailable")
        return DATA | {"values": [300, 6, 0]}

    def verified(directory):
        assert directory == out / "stream"
        order.append("verify")
        return {"epoch": 42}

    monkeypatch.setattr(nic, "_read", reading)
    monkeypatch.setattr(bench, "dual_execute", run)
    monkeypatch.setattr(bench, "verify", verified)
    args = [
        str(bindings),
        "--mac",
        "020000001122",
        "--nic-mac",
        NIC,
        "--order",
        "QI",
        "--seconds",
        "1",
        "--nic-stats",
    ]
    assert bench.main(args) == 0 and not order
    code = bench.main(
        [*args, "--execute", "a" * 16, "--out", str(out), "--epoch", "test"]
    )
    path = out / "nic.json"
    assert order[:3] == ["read", "capture_and_restore", "read"]
    if after_error:
        assert code == 1 and not path.exists() and len(order) == 3
    else:
        assert code == 0 and order[3:] == ["verify"]
        assert json.loads(path.read_bytes()) == {
            "run_epoch": 42,
            "same_adapter": True,
            "before": DATA["values"],
            "after": [300, 6, 0],
        }
