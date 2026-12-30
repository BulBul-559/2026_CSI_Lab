"""16,515,072-byte S31 bench with scripted transport faults. Never opens a device."""

import hashlib
import json
import struct
import zlib
from collections import Counter

import pytest
from test_iq_capture import lab as lab_fixture
from test_iq_wired_bench import manifest

from csi_lab import iq_capture_blocks
from csi_lab.hardware.iq_blocks import HEADER
from csi_lab.hardware.iq_uart_blocks import BLOCK, COUNT, SIZE, capture
from tools.acceptance import iq_uart_blocks as cli
from tools.acceptance.iq_blocks_overlay import MARKERS, SHORT_MARKER
from tools.acceptance.iq_build_s31_core import MARKER as CORE_MARKER
from tools.acceptance.iq_wired import dual_plan

lab = lab_fixture


class Snapshot:
    def __init__(self, lab, *, short=False):
        self.lab = lab
        self.short = short
        self.count = 22 if short else COUNT
        self.cmds = Counter()
        self.blocks = Counter()
        self.reply = None
        self.crc = "00000000"
        self.glitches = {}
        self.tag = None
        self.spoof_crc = False
        self.lost_release = False
        self.ack = None

    def attach(self, monkeypatch):
        monkeypatch.setattr(
            self.lab, "set_buffer_size", lambda rx_size: None, raising=False
        )
        monkeypatch.setattr(self.lab, "reset_input_buffer", lambda: None, raising=False)
        self.orig_write = self.lab.write
        self.orig_readline = self.lab.readline
        monkeypatch.setattr(self.lab, "write", self.write)
        monkeypatch.setattr(self.lab, "readline", self.readline)
        monkeypatch.setattr(self.lab, "read", self.read)

    def readline(self, size):
        if self.reply is not None:
            line, self.reply = self.reply, None
            assert len(line) <= size
            return line
        return self.orig_readline(size)

    def read(self, size):
        data, self.reply = self.reply, None
        assert len(data) <= size
        return data

    def write(self, line):
        if not line.startswith(b"QB"):
            return self.orig_write(line)
        assert self.lab.device.running == "iq" and self.lab.baud == 2000000
        args = line.decode().split()
        op = args[0]
        self.cmds[op] += 1
        if op == "QBINFO":
            assert args == (["QBINFO", "179456"] if self.short else ["QBINFO"])
            self.challenge = f"{self.cmds['QBINFO']:08x}"
            shape = "179456 16384 22" if self.short else "8257536 16384 1008"
            reply = f"@IQB1 READY {self.challenge} {shape} 12000 180000"
        elif op == "QBCAP":
            assert not self.tag and args[1] == self.challenge
            self.tag = args[2]
            self.raw = bytes(range(256)) * (1402 if self.short else SIZE // 256)
            self.crc = f"{zlib.crc32(self.raw) ^ int(self.spoof_crc):08x}"
            reply = (
                f"@IQB1 HELD {self.tag} DATA 179456 {self.crc} 90 1 8973 179454"
                if self.short
                else f"@IQB1 HELD {self.tag} DATA 8257536 {self.crc} 4096 1 412775 8255490"
            )
        elif op == "QBGET":
            n = int(args[2])
            assert args[1] == self.tag and 0 <= n < self.count and args[2] == f"{n:04d}"
            self.blocks[n] += 1
            payload = self.raw[n * BLOCK : (n + 1) * BLOCK]
            prefix = HEADER.pack(
                b"IQB1", bytes.fromhex(self.tag), n, n * BLOCK, len(payload), 0
            )[:-4]
            data = prefix + struct.pack("<I", zlib.crc32(prefix + payload)) + payload
            hit = self.glitches.get((n, self.blocks[n]))
            if hit == "crc":
                data = data[:-1] + bytes([data[-1] ^ 1])
            elif hit == "tag":
                data = data[:4] + bytes(16) + data[20:]
            elif hit:
                data = data[:-hit]
            self.reply = data
            return len(line)
        elif op == "QBSAVE":
            assert args[1:] == [self.tag, self.crc] and len(self.blocks) == self.count
            reply = f"@IQB1 SAVED {self.tag} {self.crc}"
            if self.lost_release:
                reply = ""
        else:
            assert args == ["QBQUIT", self.tag]
            reply = "ERR IQB1" if self.lost_release else f"@IQB1 ABANDONED {self.tag}"
        self.reply = (reply + "\n").encode()
        return len(line)


def args_for(lab, tmp, monkeypatch, *, dual=False):
    local = lab.modes.transport
    lab.device.csi_elf = (
        iq_capture_blocks.CORE_CSI_ELF if dual else iq_capture_blocks.CSI_ELF
    )
    lab.device.iq_elf = (
        iq_capture_blocks.DUAL_IQ_ELF if dual else iq_capture_blocks.IQ_ELF
    )
    local.boards[lab.mac] = local.boards[lab.mac].model_copy(
        update={
            "iq_reset": "software" if dual else "uart_rts",
            "csi_elf": lab.device.csi_elf,
            "iq_elf": lab.device.iq_elf,
        }
    )
    path = manifest(lab, tmp)
    pair = json.loads(path.read_bytes())
    pair["blocks_bench"] = True
    pair["iq"]["commands"].extend(MARKERS)
    if dual:
        pair.update(short_blocks=True, s31_core_reset=True)
        pair["iq"]["sha256"] = "e" * 64
        pair["iq"]["commands"].append(SHORT_MARKER)
        pair["csi"]["commands"].append(CORE_MARKER)
    path.write_text(json.dumps(pair))
    for kw in [{}, {"stream_bench": True}]:
        with pytest.raises(ValueError):
            dual_plan(local, lab.mac, tmp, **kw)
    bindings = tmp / "bindings.json"
    bindings.write_text(
        json.dumps(
            {"schema_version": 1, "devices": [local.boards[lab.mac].model_dump()]}
        )
    )
    monkeypatch.setattr(cli, "LocalModes", lambda *_: local)
    return [str(bindings), "--mac", lab.mac, "--reports", str(tmp), "--order", "QI"]


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_fixed_long_build_cannot_use_short_bench(lab, tmp_path, monkeypatch):
    args = args_for(lab, tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="IQB1"):
        cli.main([*args, "--pairs", "179456", "--epoch", tmp_path.name, "--preflight"])
    assert not lab.opened


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
@pytest.mark.parametrize("pairs", [179456, 8257536])
def test_dual_image_stops_on_wrong_ready_length(lab, tmp_path, monkeypatch, pairs):
    args = args_for(lab, tmp_path, monkeypatch, dual=True)
    sim = Snapshot(lab, short=pairs == 179456)
    sim.attach(monkeypatch)

    def write(line):
        sent = sim.write(line)
        if line.startswith(b"QBINFO"):
            current = b"179456 16384 22" if sim.short else b"8257536 16384 1008"
            other = b"8257536 16384 1008" if sim.short else b"179456 16384 22"
            sim.reply = sim.reply.replace(current, other)
        return sent

    monkeypatch.setattr(lab, "write", write)
    dest = tmp_path / "wrong"
    assert (
        cli.main(
            [
                *args,
                "--pairs",
                str(pairs),
                "--epoch",
                tmp_path.name,
                "--execute",
                lab.device.boot,
                "--out",
                str(dest),
            ]
        )
        == 1
    )
    assert sim.cmds == Counter(QBINFO=1)
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_realistic_losses_recover_only_damaged_blocks(lab, tmp_path, monkeypatch):
    args = args_for(lab, tmp_path, monkeypatch)
    sim = Snapshot(lab)
    sim.glitches = {(0, 1): 102, (541, 1): 237, (1007, 1): "crc"}
    sim.attach(monkeypatch)
    assert cli.main(args) == 0 and not lab.opened
    with pytest.raises(SystemExit):
        cli.main([*args, "--execute", lab.device.boot])
    args += ["--epoch", tmp_path.name]
    assert cli.main([*args, "--preflight"]) == 0
    assert lab.commands == ["MINFO"]
    dest = tmp_path / "one"
    assert cli.main([*args, "--execute", lab.device.boot, "--out", str(dest)]) == 0
    result = json.loads((dest / "result.json").read_bytes())
    item = result["capture"]
    assert item["verified"] and item["released"] and not item["abandoned"]
    assert (
        item["retry_indices"] == [0, 541, 1007]
        and item["short_reads"] == 2
        and item["crc_errors"] == 1
    )
    assert item["sha256"] == hashlib.sha256(sim.raw).hexdigest()
    assert (dest / "capture.iq8").read_bytes() == sim.raw
    assert sim.cmds == Counter(QBINFO=1, QBCAP=1, QBGET=1011, QBSAVE=1)
    assert (
        result["restored"]
        and lab.commands.count("MCOMMIT") == 2
        and lab.device.running == "csi"
    )


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
@pytest.mark.parametrize("problem", ["crc", "exhausted", "tag", "release"])
def test_ambiguous_or_unverified_data_never_restores(
    lab, tmp_path, monkeypatch, problem
):
    args = args_for(lab, tmp_path, monkeypatch)
    sim = Snapshot(lab)
    sim.attach(monkeypatch)
    if problem == "crc":
        sim.spoof_crc = True
    elif problem == "exhausted":
        sim.glitches = {(5, n): 237 for n in (1, 2, 3)}
    elif problem == "tag":
        sim.glitches = {(1, 1): "tag"}
    else:
        sim.lost_release = True
    dest = tmp_path / "failed"
    assert (
        cli.main(
            [
                *args,
                "--epoch",
                tmp_path.name,
                "--execute",
                lab.device.boot,
                "--out",
                str(dest),
            ]
        )
        == 1
    )
    result = json.loads((dest / "result.json").read_bytes())
    assert not result["restored"] and not result["success"]
    assert sim.cmds["QBCAP"] == 1 and sim.cmds["QBQUIT"] == 1
    assert result["capture"]["abandoned"] == (problem != "release")
    assert (dest / "capture.iq8").exists() == (problem == "release")
    assert lab.commands.count("MCOMMIT") == 1 and lab.device.running == "iq"
    if problem == "exhausted":
        assert sim.blocks[5] == 3 and sim.cmds["QBGET"] == 8
    if problem == "tag":
        assert sim.blocks[1] == 1


def test_denied_before_serial(tmp_path):
    with pytest.raises(PermissionError):
        capture(None, None, tmp_path / "out", evidence={}, allowed=lambda: False)
