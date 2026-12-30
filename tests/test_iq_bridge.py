"""Wireless maintenance CLI against a fake bridge UART. No board access."""

import json
from types import SimpleNamespace

import pytest

from csi_lab.hardware.iq_mode import ModeError, ModeTransaction
from csi_lab.iq_local import Enrollment
from tools.acceptance import iq_bridge
from tools.acceptance.iq_mode import SimulatedDevice

EPOCH = "isolated-iq-bridge-test"


@pytest.mark.parametrize("verb", ["MPREP", "MCOMMIT", "MCONFIRM"])
def test_lease_lost_during_bridge_handshake(verb, monkeypatch):
    link = Relay("C5")
    permitted = True
    read = link.readline

    def revoke(size):
        nonlocal permitted
        reply = read(size)
        if (
            reply.startswith(b"@MODE ")
            and link.commands
            and (
                (verb == "MPREP" and link.commands == ["MINFO"])
                or (verb == "MCOMMIT" and link.commands[-1] == "MPREP")
                or (
                    verb == "MCONFIRM"
                    and link.leaf.running == "iq"
                    and link.commands[-1] == "MINFO"
                )
            )
        ):
            permitted = False
        return reply

    monkeypatch.setattr(link, "readline", revoke)
    tx = ModeTransaction(link.local, generation=1, authorized=lambda: permitted)
    result = tx.switch([link.leaf.target("iq")])[link.leaf.mac]
    assert not permitted and result.error == "NOT_AUTHORIZED"
    assert verb not in link.commands and not result.success


class Relay:
    def __init__(self, model):
        self.bridge = SimulatedDevice("020000000000", boots=7)
        self.leaf = SimulatedDevice("020000000001")
        self.cfg = Enrollment.model_validate(
            {
                "schema_version": 1,
                "devices": [
                    {
                        "model": model,
                        "mac": self.bridge.mac,
                        "serial": "private-serial",
                        "bridge": True,
                        "csi_elf": self.bridge.csi_elf,
                        "iq_elf": self.bridge.iq_elf,
                    }
                ],
                "wireless_controls": [
                    {
                        "model": "C5",
                        "mac": self.leaf.mac,
                        "via": self.bridge.mac,
                        "csi_elf": self.leaf.csi_elf,
                        "iq_elf": self.leaf.iq_elf,
                    }
                ],
            }
        )
        vid, pid = (0x10C4, 0xEA60) if model == "S31" else (0x1A86, 0x55D3)
        port = SimpleNamespace(
            device="fake", serial_number="private-serial", vid=vid, pid=pid
        )
        self.local = iq_bridge.link(
            self.cfg, self.leaf.mac, ports=lambda: [port], opener=self.open
        )
        self.commands = []
        self.reset_bridge = False

    def open(self, name, baud):
        assert name == "fake"
        assert baud == (921600 if self.cfg.devices[0].model == "S31" else 4000000)
        return self

    def write(self, data):
        assert len(data) <= 192
        if data == b"MINFO\n":
            answer = self.bridge.info()
        else:
            prefix = f"WBR {self.bridge.boot} {self.leaf.mac} "
            assert data.decode().startswith(prefix)
            args = data.decode()[len(prefix) :].split()
            assert args[0] in ("MINFO", "MPREP", "MCOMMIT", "MABORT", "MCONFIRM")
            self.commands.append(args[0])
            try:
                reply = self.leaf.handle(args, 0)
                answer = f"@WBR {self.leaf.mac} {reply}"
            except TimeoutError:
                answer = "@WERR UNKNOWN"
            if self.reset_bridge and args[0] == "MPREP":
                self.bridge.boots += 1
        self.reply = (answer + "\n").encode()
        return len(data)

    def readline(self, size):
        assert len(self.reply) < size
        return self.reply

    def close(self):
        pass

    def inspect(self):
        return iq_bridge.preflight(self.local, self.leaf.mac, EPOCH)["fingerprint"]

    def run(self, fp, path):
        report = iq_bridge.execute(self.local, self.leaf.mac, EPOCH, fp, path)
        raw = (path / "result.json").read_text(encoding="utf-8")
        assert json.loads(raw) == report and "private-serial" not in raw
        return report


@pytest.mark.parametrize("model", ["C5", "S31"])
@pytest.mark.parametrize("fault", ["", "commit_ack", "confirm_ack"])
def test_only_leaf_reboots_and_no_repeat_on_lost_ack(tmp_path, model, fault):
    r = Relay(model)
    r.leaf.faults.add(fault)
    fp = r.inspect()
    assert r.commands == ["MINFO"]
    out = tmp_path / "case"
    result = r.run(fp, out)
    assert result["success"] and result["restored"]
    assert result["bridge_before"] == result["bridge_after"]
    assert r.leaf.running == "csi" and r.leaf.boots == 3 and r.bridge.boots == 7
    assert r.commands.count("MCOMMIT") == 2
    assert r.commands.count("MCONFIRM") == 2
    n = len(r.commands)
    with pytest.raises(FileExistsError):
        r.run(fp, out)
    assert len(r.commands) == n
    stale = r.run(fp, tmp_path / "reuse")
    assert not stale["success"] and stale["error"] == "MODE_PREFLIGHT_CHANGED"
    assert r.commands[n:] == ["MINFO"]


@pytest.mark.parametrize("mutation", ["leaf", "bridge", "serial", "epoch"])
def test_stale_fingerprint_prevents_any_prepare(tmp_path, mutation):
    r = Relay("C5")
    fp = r.inspect()
    if mutation == "serial":
        r.cfg.devices[0].serial = "other"
        meta = r.local.ports()[0]
        meta.serial_number = "other"
    elif mutation == "epoch":
        fp = iq_bridge.preflight(r.local, r.leaf.mac, "other")["fingerprint"]
    else:
        getattr(r, mutation).boots += 1
    result = r.run(fp, tmp_path / "refused")
    assert result["error"] == "MODE_PREFLIGHT_CHANGED" and set(r.commands) == {"MINFO"}


def test_bridge_change_after_prepare_isolated(tmp_path):
    r = Relay("S31")
    r.reset_bridge = True
    report = r.run(r.inspect(), tmp_path / "isolated")
    assert not report["success"] and report["error"] == "MODE_BRIDGE_CHANGED"
    assert r.commands[-1] == "MPREP" and "MCOMMIT" not in r.commands


def test_wireless_only_and_verified_images():
    r = Relay("C5")
    with pytest.raises(ValueError):
        iq_bridge.link(r.cfg, r.bridge.mac)
    r.cfg.devices[0].bridge = False
    with pytest.raises(ValueError):
        iq_bridge.link(r.cfg, r.leaf.mac)
    r.cfg.devices[0].bridge = True
    r.leaf.iq_elf = "b" * 64
    with pytest.raises(ModeError, match="PREFLIGHT_MISMATCH"):
        r.inspect()


def test_cli_explicit_two_steps(tmp_path, monkeypatch, capsys):
    r = Relay("S31")
    path = tmp_path / "private.json"
    path.write_text(r.cfg.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(iq_bridge, "link", lambda cfg, mac: r.local)
    args = [str(path), "--mac", r.leaf.mac, "--epoch", EPOCH]
    iq_bridge.main(args)
    assert json.loads(capsys.readouterr().out)["offline"] and not r.commands
    iq_bridge.main(args + ["--preflight"])
    fp = json.loads(capsys.readouterr().out)["fingerprint"]
    assert r.commands == ["MINFO"]
    out = tmp_path / "test"
    iq_bridge.main(args + ["--execute", fp, "--out", str(out)])
    assert json.loads((out / "result.json").read_bytes())["success"]
