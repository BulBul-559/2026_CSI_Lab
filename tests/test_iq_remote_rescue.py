"""Original radio trial and wired recovery use two independent in-memory ports."""

import json
import shutil
from types import SimpleNamespace

import pytest
from test_iq_bridge import EPOCH
from test_iq_remote import RemoteBench, _read, _write
from test_iq_retained_read import Frozen

from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.iq_local import Enrollment, LocalModes
from tools.acceptance import iq_remote_rescue as rescue


class Direct(Frozen):
    def __init__(self, info, raw, n):
        super().__init__(info, raw, n)
        self.state = "PARTIAL"
        self.closed = 0
        self.diag = (
            "IQ8CHAIN 179456 step 25 ready 47011 64554 dma 64552 stop 179456 "
            "cycles 2153472 missing 0 check 1 signature 1 primed 0 staged 1 1600 "
            f"14 2304 status ESP_OK crc {self.crc}\n"
        ).encode()

    def write(self, request):
        if request == b"IDIAG\n":
            assert not self.pending
            self.calls.append("IDIAG")
            self.pending = self.diag
            return len(request)
        if request.startswith(b"IHFREE "):
            assert not self.pending and "IHFREE" not in self.calls
            assert self.state == "DRAINED" and set(self.indices) == set(range(88))
            assert request == f"IHFREE {self.id} {self.crc} SAVED\n".encode()
            self.calls.append("IHFREE")
            if self.fault == "lost_ack":
                raise TimeoutError
            self.pending = f"@IHFREE 1 {self.id} {self.crc} RELEASED\n".encode()
            if self.fault != "still_busy":
                self.fault = "idle"
            return len(request)
        n = super().write(request)
        if len(set(self.indices)) == 88:
            self.state = "DRAINED"
        return n

    def close(self):
        self.closed += 1


class RescueBench:
    def __init__(self, root, monkeypatch, fault="noend"):
        self.radio = r = RemoteBench(root, monkeypatch, fault)
        self.report = r.run()
        self.root, self.out = r.out, root / "rescue"
        self.cfg = Enrollment.model_validate(
            {
                "schema_version": 1,
                "devices": [
                    {
                        "model": "C5",
                        "mac": r.leaf.mac,
                        "serial": "test-B",
                        "csi_elf": r.leaf.csi_elf,
                        "iq_elf": r.leaf.iq_elf,
                    }
                ],
            }
        )
        self.port = SimpleNamespace(
            device="fake-B", serial_number="test-B", vid=0x1A86, pid=0x55D3
        )
        self.local = LocalModes(
            self.cfg.devices, ports=lambda: [self.port], opener=self.open
        )
        self.wire = Direct(
            ModeInfo(**self.report["switch"]["observed"]),
            r.leaf.raw,
            self.report["round_no"],
        )
        monkeypatch.setattr(rescue, "SERIALS", {"test-B": 1})
        self.args = self.local, self.root, r.b, EPOCH

    def open(self, name, baud):
        assert name == "fake-B" and baud == 4_000_000
        return self.wire

    def read(self, release=True, *, ticket=None):
        ticket = ticket or rescue.rescue(*self.args, release_saved=release)
        report = rescue.rescue(
            *self.args, ticket=ticket, dest=self.out, release_saved=release
        )
        assert report == _read(self.out / "result.json")
        assert set(self.wire.calls) <= {"MINFO", "IDIAG", "IHOLD", "IHGET", "IHFREE"}
        for path in self.out.glob("*.json"):
            text = path.read_text("utf-8")
            assert all(s not in text for s in (EPOCH, ticket, "test-B", "fake-B"))
        return report


@pytest.mark.parametrize("radio_fault", ["noend", "change", "exhaust"])
@pytest.mark.parametrize("release", [False, True])
def test_verified_recopy_is_distinct_from_original_failure(
    tmp_path, monkeypatch, radio_fault, release
):
    b = RescueBench(tmp_path, monkeypatch, radio_fault)
    source = {p.name: p.read_bytes() for p in b.root.iterdir()}
    requests = list(b.radio.commands)
    ticket = rescue.rescue(*b.args, release_saved=release)
    assert b.wire.calls == ["MINFO", "IDIAG", "MINFO", "IHOLD"]
    assert not b.out.exists()
    result = b.read(release, ticket=ticket)
    assert result["stage"] == "done" and result["storage_confirmed"]
    assert result["released"] is release and not result["original_success"]
    assert result["blocks"] == 88 and result["bytes"] == 358912
    assert result["wireless_prefix_matches"] and result["crc32"] == b.wire.crc
    assert (b.out / "retained.iq8").read_bytes() == b.radio.leaf.raw
    assert b.wire.indices == list(range(88)) and b.wire.closed == 2
    assert b.wire.calls.count("IHFREE") == int(release)
    if release:
        before = _read(b.out / "before-release.json")
        assert before["storage_confirmed"] and before["after"]["state"] == "DRAINED"
        assert result["release_ack"] and b.wire.calls[-1] == "MINFO"
    assert source == {p.name: p.read_bytes() for p in b.root.iterdir()}
    assert b.radio.commands == requests


@pytest.mark.parametrize("fault", ["WSNAP", "WFREE", "failed", "WSTAT"])
def test_unknown_or_failed_operation_never_grants_a_second_release(
    tmp_path, monkeypatch, fault
):
    b = RescueBench(tmp_path, monkeypatch, fault)
    with pytest.raises(ValueError):
        rescue.rescue(*b.args, release_saved=True)
    assert not b.wire.calls
    result = b.read(False)
    assert result["storage_confirmed"] and not result["released"]
    assert "IHFREE" not in b.wire.calls


@pytest.mark.parametrize("fault", ["WSTAT", "noend", "WFREE", "WSNAP"])
def test_original_overlay_only_allows_info_while_held(tmp_path, monkeypatch, fault):
    b = RescueBench(tmp_path, monkeypatch, fault)
    b.wire.diag = b"ERR IH BUSY\n"
    release = fault == "noend"
    if not release:
        with pytest.raises(ValueError):
            rescue.rescue(*b.args, release_saved=True)
    result = b.read(release)
    assert result["stage"] == "done" and result["released"] is release
    assert result["before"]["receipt"] is result["after"]["receipt"] is None
    assert not result["diagnostic_available"]
    assert result["wireless_status_bound"] is (fault in ("noend", "WFREE"))
    assert result["crc32"] == b.wire.crc
    assert (b.out / "retained.iq8").read_bytes() == b.wire.raw


@pytest.mark.parametrize("fault", ["initial_crc", "observed_crc", "drained_bit"])
def test_original_overlay_denies_release_on_changed_retention(
    tmp_path, monkeypatch, fault
):
    b = RescueBench(tmp_path, monkeypatch)
    b.wire.diag = b"ERR IH BUSY\n"
    b.wire.fault = fault
    if fault != "drained_bit":
        with pytest.raises(ValueError):
            b.read()
        assert not b.wire.indices
    else:
        assert b.read()["stage"] == "after"
    assert "IHFREE" not in b.wire.calls


@pytest.mark.parametrize(
    "mutate",
    [
        "epoch",
        "leaf",
        "registration",
        "serial",
        "round",
        "reservation",
        "before",
        "switch",
        "never_requested",
        "already_attempted",
        "after_release",
        "before_release",
        "version",
        "crc",
        "tag",
        "order",
    ],
)
def test_identity_original_and_manifest_must_agree(tmp_path, monkeypatch, mutate):
    b = RescueBench(tmp_path, monkeypatch)
    r = b.report
    if mutate == "epoch":
        b.args = (*b.args[:3], EPOCH + "-changed")
    elif mutate == "leaf":
        _write(b.radio.b, dict(_read(b.radio.b), radio_app="csi"))
    elif mutate == "registration":
        b.cfg.devices[0].iq_elf = "1" * 64
    elif mutate == "serial":
        monkeypatch.setattr(rescue, "SERIALS", {"test-B": 0})
    elif mutate == "round":
        r["round_no"] += 1
    elif mutate == "reservation":
        _write(b.root / "reservation.json", {})
    elif mutate == "before":
        _write(b.root / "before-snapshot.json", {})
    elif mutate == "switch":
        r["switch"]["status"] = "uncertain"
    elif mutate == "never_requested":
        r.update(stage="switch", requested=False)
    elif mutate == "already_attempted":
        r["release_requested"] = True
    elif mutate == "after_release":
        _write(b.root / "after-release.json", {})
    elif mutate == "before_release":
        _write(b.root / "before-release.json", {})
    elif mutate == "version":
        r["scope"] = "c5-remote-passive-ch11/0"
    elif mutate == "crc":
        r["status_before"]["crc32"] = "12345678"
    elif mutate == "tag":
        r["transfer"]["segment_tag"] = "a" * 32
    else:
        r["plan"]["order_verified"] = True
    _write(b.root / "result.json", r)
    with pytest.raises(rescue.ERRORS):
        b.read()
    assert not b.wire.indices and not b.out.exists() and "IHFREE" not in b.wire.calls


@pytest.mark.parametrize(
    "fault",
    [
        "boot",
        "idle",
        "initial_crc",
        "observed_crc",
        "empty",
        "signature",
        "timing",
        "drained",
    ],
)
def test_live_identity_diagnostic_and_hold_required_before_copy(
    tmp_path, monkeypatch, fault
):
    b = RescueBench(tmp_path, monkeypatch, "exhaust")
    wire = b.wire
    if fault == "empty":
        wire.diag = b"ERR IDIAG\n"
    elif fault == "signature":
        wire.diag = wire.diag.replace(b"signature 1", b"signature 0")
    elif fault == "timing":
        wire.diag = wire.diag.replace(b"2153472", b"2163472")
    elif fault == "drained":
        wire.state = "DRAINED"
    else:
        wire.fault = fault
    with pytest.raises(rescue.ERRORS):
        b.read()
    assert wire.closed == 1 and not wire.indices and not b.out.exists()


@pytest.mark.parametrize(
    "fault",
    [
        "wrong",
        "tag",
        "body",
        "corrupt",
        "unplug",
        "rejected",
        "repair",
        "not_drained",
        "lost_ack",
        "still_busy",
    ],
)
def test_targeted_retries_only_never_repeat_release(tmp_path, monkeypatch, fault):
    b = RescueBench(tmp_path, monkeypatch, "exhaust")
    wire = b.wire
    wire.fault = fault
    if fault == "not_drained":
        wire.after = "PARTIAL"
    result = b.read()
    if fault == "repair":
        assert result["released"] and result["retries"] == 2
        assert wire.indices == [0, 1, 2, 2, 2, *range(3, 88)]
        return
    assert not result["released"] and result["stage"] != "done"
    if fault in ("lost_ack", "still_busy"):
        assert wire.calls.count("IHFREE") == 1 and result["storage_confirmed"]
        with pytest.raises(ValueError):
            rescue.rescue(*b.args, release_saved=True)
        assert wire.calls.count("IHFREE") == 1
    else:
        assert "IHFREE" not in wire.calls
        if fault != "not_drained":
            partial = (b.out / "retained.partial").read_bytes()
            assert len(partial) >= 8192 and partial[:8192] == wire.raw[:8192]


@pytest.mark.parametrize("changed", ["source", "retained", "prefix"])
def test_mutations_do_not_release(tmp_path, monkeypatch, changed):
    b = RescueBench(tmp_path, monkeypatch)
    orig = rescue._checkpoint
    if changed == "prefix":
        path = b.root / "wireless.partial"
        path.write_bytes(b"\xff" + path.read_bytes()[1:])
    else:

        def intercept(path, report):
            result = orig(path, report)
            if path.name == "before-release.json":
                if changed == "source":
                    _write(b.root / "result.json", {})
                else:
                    (b.out / "retained.iq8").write_bytes(bytes(358912))
            return result

        monkeypatch.setattr(rescue, "_checkpoint", intercept)
    result = b.read()
    assert not result["released"] and result["stage"] == "before_release"
    assert "IHFREE" not in b.wire.calls


def test_ticket_binds_source_path_and_release_scope(tmp_path, monkeypatch):
    b = RescueBench(tmp_path, monkeypatch, "exhaust")
    ticket = rescue.rescue(*b.args)
    with pytest.raises(ValueError):
        b.read(True, ticket=ticket)
    dest = tmp_path / "copy"
    shutil.copytree(b.root, dest)
    with pytest.raises(ValueError):
        rescue.rescue(b.local, dest, b.radio.b, EPOCH, ticket=ticket, dest=b.out)
    for directory in (b.root, b.root / "child", dest):
        with pytest.raises(ValueError):
            rescue.rescue(*b.args, ticket=ticket, dest=directory)
    assert not b.out.exists() and not b.wire.indices


def test_cli_is_offline_by_default_and_never_prints_identity(
    tmp_path, monkeypatch, capsys
):
    b = RescueBench(tmp_path, monkeypatch, "WSTAT")
    cfg = tmp_path / "test.json"
    cfg.write_text(b.cfg.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(rescue, "LocalModes", lambda devices: b.local)
    args = [str(cfg), str(b.root), "--leaf-report", str(b.radio.b), "--epoch", EPOCH]
    assert rescue.main(args) == 0
    assert not b.wire.calls and json.loads(capsys.readouterr().out)["offline"]
    assert rescue.main([*args, "--preflight"]) == 0
    ticket = capsys.readouterr().out.strip()
    assert rescue.main([*args, "--read", ticket, "--out", str(b.out)]) == 0
    text = capsys.readouterr().out
    assert json.loads(text)["storage_confirmed"] and "IHFREE" not in b.wire.calls
    assert all(s not in text for s in (EPOCH, ticket, "test-B", b.radio.leaf.mac))
