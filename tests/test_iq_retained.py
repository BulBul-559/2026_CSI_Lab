"""Retained snapshot host checks using only synthetic IQ and in-memory UARTs."""

import json
import os
import zlib
from dataclasses import replace

import pytest
from test_iq_anchor import Board, execute

from csi_lab.hardware.iq_anchor import PAIRS, RATE
from csi_lab.signal.iq_receipt import verify_capture
from tools.acceptance import iq_retained as retained
from tools.acceptance.iq_anchor import _save_receivers


class HeldBoard(Board):
    def __init__(self):
        super().__init__(1)
        self.raw = b"XY" + self.raw[2:-2] + b"YX"
        self.crc = f"{zlib.crc32(self.raw):08x}"
        self.reply = self.header()
        self.held = False
        self.ep = retained.HostEndpoint(self, self.initial)
        self.fail = ""
        self.before_reply = lambda _: None

    def write(self, raw):
        cmd, *args = raw.decode("ascii").strip().split()
        if cmd not in ("IHOLD", "IHCHECK", "IHFREE", "MINFO"):
            return super().write(raw)
        self.calls.append(cmd)
        key = f"{self.boot} 1"
        if cmd == "MINFO":
            idle = not self.held or self.fail == "idle"
            answer = f"@MODE 1 {self.mac} {self.boot} iq {self.elf} {'b' * 64} valid {int(idle)} -"
            if self.fail == "stale":
                answer = answer.replace(self.boot, "9" * 16)
            if self.fail == "other":
                answer = answer.replace("b" * 64, "c" * 64)
        elif cmd == "IHOLD":
            assert args == [self.boot, "1"]
            answer = f"@IHOLD 1 {key} DRAINED {len(self.raw)} {self.crc} {self.crc} 1"
            if self.fail in ("PARTIAL", "CHANGED"):
                answer = answer.replace("DRAINED", self.fail)
            if self.fail == "crc":
                answer = answer.replace(self.crc, "00000000")
            if self.fail == "round":
                answer = answer.replace(key, f"{self.boot} 2")
        elif cmd == "IHCHECK":
            assert args[:2] == [self.boot, "1"]
            off, size = map(int, args[2:])
            assert size == 4096 and off in (0, len(self.raw) - size)
            crc = zlib.crc32(self.raw[off : off + size])
            if self.fail == ("tail" if off else "head"):
                crc ^= 1
            answer = f"@IHCHECK 1 {key} {off} {size} {crc:08x}"
        else:
            assert args == [self.boot, "1", self.crc, "SAVED"]
            self.held = self.fail == "stuck"
            if self.fail == "ack_lost":
                raise TimeoutError("private transport path")
            answer = f"@IHFREE 1 {key} {self.crc} RELEASED"
            if self.fail == "wrong_ack":
                answer = answer.replace("RELEASED", "DISCARDED")
        self.before_reply(cmd)
        if self.fail == cmd:
            answer = "unexpected private token"
        self.pending = (answer + "\n").encode()
        return len(raw)

    def read(self, n):
        chunk = super().read(n)
        self.held = self.offset == len(self.raw)
        return chunk


def _saved(dest):
    rx = HeldBoard()
    rx.held = True
    item = {
        **verify_capture(rx.raw, rx.reply, PAIRS, RATE),
        "receipt": rx.reply,
        "anchor": True,
        "verified": True,
        "raw": rx.raw,
    }
    outcome = {
        "members": {rx.mac: rx.boot},
        "round_no": 1,
        "sent": True,
        "receivers": {rx.mac: item},
    }
    assert _save_receivers(dest, outcome) and "raw" not in item
    return rx, outcome, item


def test_actual_coordinator_then_read_only_then_explicit_release(tmp_path, monkeypatch):
    tx, rx = Board(0), HeldBoard()
    outcome = execute([tx, rx])
    assert outcome["trigger_verified"] and rx.held
    assert rx.calls == ["MINFO", "IARM", "MINFO"]
    assert _save_receivers(tmp_path, outcome)
    syncs = []
    fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (fsync(fd), syncs.append(fd)))
    snap = json.dumps(outcome)
    observed = retained.verify(rx.ep, tmp_path, outcome)
    assert syncs and not observed["released"]
    assert rx.calls[-4:] == ["MINFO", "IHOLD", "IHCHECK", "IHCHECK"]
    assert "IHFREE" not in rx.calls
    assert observed["blocks"][0]["crc32"] != observed["blocks"][1]["crc32"]
    assert observed["bytes"] == len(rx.raw)
    ack = retained.confirm_saved(rx.ep, tmp_path, outcome)
    assert ack == {**observed, "released": True}
    assert not rx.held and rx.calls[-2:] == ["IHFREE", "MINFO"]
    assert snap == json.dumps(outcome)
    assert str(tmp_path) not in json.dumps(ack) and tx.tag not in json.dumps(ack)
    with pytest.raises(ValueError):
        retained.confirm_saved(rx.ep, tmp_path, outcome)
    with pytest.raises(ValueError):
        rx.ep.request(
            f"IARM {rx.boot} {tx.mac} 1 {tx.tag} 50000 5000", f"IARMED {rx.boot} 1"
        )
    assert rx.calls.count("IHFREE") == rx.calls.count("IARM") == 1


@pytest.mark.parametrize(
    "error",
    [
        "storage_error",
        "error",
        "raw",
        "anchor",
        "verified",
        "sha256",
        "payload_sha256",
        "file",
        "bytes",
        "board",
        "check",
        "receipt",
        "crc32",
        "missing",
        "rate_hz",
        "signature",
        "sample_count",
        "status",
        "disk",
        "round",
        "boot",
        "fsync",
        "model",
    ],
)
def test_invalid_storage_or_identity_never_contacts_board(tmp_path, error, monkeypatch):
    rx, outcome, item = _saved(tmp_path)
    ep = rx.ep
    if error == "disk":
        (tmp_path / item["file"]).write_bytes(bytes(len(rx.raw)))
    elif error == "round":
        outcome["round_no"] = True
    elif error == "boot":
        outcome["members"][rx.mac] = "a" * 16
    elif error == "fsync":

        def fault(_):
            raise OSError("private disk path")

        monkeypatch.setattr(os, "fsync", fault)
    elif error == "model":
        ep = replace(ep, model="S31")
    elif error == "receipt":
        item["receipt"] = rx.reply.replace("step 25", "step 24")
    elif error == "check":
        item["check"] = True
    else:
        item[error] = "invalid"
    with pytest.raises((ValueError, OSError)) as caught:
        retained.confirm_saved(ep, tmp_path, outcome)
    assert "private" not in str(caught.value) and not rx.calls and rx.held


@pytest.mark.parametrize(
    "fault",
    [
        "stale",
        "other",
        "idle",
        "MINFO",
        "IHOLD",
        "IHCHECK",
        "PARTIAL",
        "CHANGED",
        "crc",
        "round",
        "head",
        "tail",
    ],
)
def test_no_release_when_query_disagrees(tmp_path, fault):
    rx, outcome, _ = _saved(tmp_path)
    rx.fail = fault
    with pytest.raises(ValueError) as caught:
        retained.confirm_saved(rx.ep, tmp_path, outcome)
    assert "private" not in str(caught.value)
    assert rx.held and "IHFREE" not in rx.calls


def test_recheck_disk_after_block_queries(tmp_path):
    rx, outcome, item = _saved(tmp_path)

    def damage(cmd):
        if cmd == "IHCHECK":
            (tmp_path / item["file"]).write_bytes(bytes(len(rx.raw)))

    rx.before_reply = damage
    with pytest.raises(ValueError):
        retained.confirm_saved(rx.ep, tmp_path, outcome)
    assert rx.held and "IHFREE" not in rx.calls


@pytest.mark.parametrize("fault", ["ack_lost", "wrong_ack", "stuck", "IHFREE"])
def test_no_retry_on_ambiguous_release(tmp_path, fault):
    rx, outcome, _ = _saved(tmp_path)
    rx.fail = fault
    with pytest.raises(retained.ReleaseUncertain) as caught:
        retained.confirm_saved(rx.ep, tmp_path, outcome)
    assert "private" not in str(caught.value)
    assert rx.calls.count("IHFREE") == 1
    assert "IARM" not in rx.calls
