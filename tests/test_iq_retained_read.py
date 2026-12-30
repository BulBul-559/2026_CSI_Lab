"""An exclusive in-memory UART and explicit failed-trial records only."""

import json
import re
import struct
import zlib
from dataclasses import replace

import pytest
from test_iq_events import fixture

from csi_lab.hardware.iq_anchor import Endpoint
from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.signal.iq_events import digest
from tools.acceptance import iq_retained_read as retained
from tools.acceptance.iq_anchor import fingerprint
from tools.acceptance.iq_build_bench import PRIORITY_TAIL


class Frozen:
    def __init__(self, info, raw, n):
        self.raw = raw
        self.info = info
        self.id = f"{info.boot} {n}"
        self.crc = f"{zlib.crc32(raw):08x}"
        self.calls = []
        self.indices = []
        self.pending = b""
        self.tag = None
        self.state = "DRAINED"
        self.fault = None
        self.target = 2
        self.after = None

    def write(self, request):
        assert not self.pending
        s = request.decode("ascii")
        self.calls.append(s.split()[0])
        i = self.info
        if s == "MINFO\n":
            idle = int(self.fault == "idle")
            boot = "0" * 16 if self.fault == "boot" else i.boot
            self.pending = (
                f"@MODE 1 {i.mac} {boot} iq {i.running_elf} {i.other_elf} valid {idle} {i.last_op}\n"
            ).encode()
        elif s == f"IHOLD {self.id}\n":
            mode = self.state
            if self.indices and self.after:
                mode = self.after
            drained = int(mode == "DRAINED")
            data = f"@IHOLD 1 {self.id} {mode} 358912 {self.crc} {self.crc} {drained}\n"
            if self.fault == "initial_crc":
                data = data.replace(self.crc, "00000000")
            if self.fault == "observed_crc":
                data = data.replace(f"{self.crc} {drained}", f"12345678 {drained}")
            if self.fault == "drained_bit":
                data = data[:-2] + "0\n"
            self.pending = data.encode()
        else:
            match = re.fullmatch(
                rf"IHGET {self.id} {self.crc} ([0-9a-f]{{32}}) (0|[1-9][0-9]?)\n", s
            )
            assert match, "Unexpected request"
            tag, idx = match[1], int(match[2])
            if self.tag is None:
                self.tag = tag
            assert self.tag == tag and idx < 88
            self.indices.append(idx)
            fault = self.fault if idx == self.target else None
            if fault == "wrong":
                idx += 1
            start = idx * 4096
            payload = self.raw[start : start + 4096]
            assert len(payload) == (2560 if idx == 87 else 4096)
            if fault == "body":
                payload = bytes([payload[0] ^ 1]) + payload[1:]
            prefix = struct.pack(
                "<4s16sIII",
                b"IQB1",
                bytes.fromhex(tag) if fault != "tag" else bytes(16),
                idx,
                start,
                len(payload),
            )
            packet = prefix + struct.pack("<I", zlib.crc32(prefix + payload)) + payload
            if fault == "short_write":
                return 0
            if fault == "rejected":
                self.pending = b"ERR IHGET\n"
                return len(request)
            if fault == "unplug":
                raise OSError("private COM name")
            if fault == "corrupt" or (
                fault == "repair" and self.indices.count(idx) == 1
            ):
                packet = packet[:-1] + bytes([packet[-1] ^ 1])
            if fault == "repair" and self.indices.count(idx) == 2:
                packet = packet[:203]
            if fault == "absent":
                packet = b""
            self.pending = packet
        return len(request)

    def read_until(self, delim, n):
        assert self.pending.endswith(delim)
        reply, self.pending = self.pending, b""
        return reply

    def read(self, n):
        n = min(n, 503)  # split UART chunks; partial replies leave an empty read
        chunk, self.pending = self.pending[:n], self.pending[n:]
        return chunk


def _case(tmp_path, *, verified=False):
    root, _ = fixture(tmp_path)
    report = json.loads((root / "result.json").read_bytes())
    report.pop("recovery")
    report.pop("after")
    report.update(
        restored=False, recovery_deferred=True, error="RETENTION_NOT_CONFIRMED"
    )
    plan = report["plan"]
    plan.update(
        retained_bench=True,
        no_announce=True,
        first_anomaly=True,
        trace_tail=list(PRIORITY_TAIL),
    )
    trial = report["round"]
    trial["plan_hash"] = fingerprint(plan)
    mac = plan["rx"][0]
    info = ModeInfo(**report["switch"][mac]["observed"])
    board = Frozen(info, (root / (mac + ".iq8")).read_bytes(), trial["round_no"])
    item = trial["receivers"][mac]
    if not verified:
        item.pop("sha256")
        item.update(
            verified=False,
            error="private UART timeout",
            payload_sha256=digest(board.raw[:83]),
            bytes=83,
            file=mac + ".partial",
        )
        trial["trigger_verified"] = False
    return Endpoint(board, info), report, tmp_path / "recovery"


def _recover(ep, report, dest):
    return retained.recover(ep, report, dest, allowed=lambda: True)


@pytest.mark.parametrize("state", ["PARTIAL", "DRAINED"])
def test_probe_and_copy_only_held_segment(tmp_path, state):
    ep, report, dest = _case(tmp_path, verified=state == "DRAINED")
    board = ep.wire
    board.state = state
    original = json.dumps(report)
    snap = retained.probe(ep, report)
    assert board.calls == ["MINFO", "IHOLD"]
    assert snap["state"] == state and snap["source_sha256"] == fingerprint(report)
    assert not dest.exists()
    result = _recover(ep, report, dest)
    assert result == json.loads((dest / "evidence.json").read_bytes())
    assert result["before"] == result["after"] == snap
    assert result["segment_tag"] == board.tag
    assert not result["released"] and not result["retries"]
    assert result["sha256"] == digest(board.raw)
    assert result["original_verified"] is (state == "DRAINED")
    assert result["blocks"] == 88 and result["bytes"] == 358912
    assert result["receipt"] == report["round"]["receivers"][ep.identity.mac]["receipt"]
    assert board.raw == (dest / "retained.iq8").read_bytes()
    assert original == json.dumps(report)
    for private in (
        ep.identity.mac,
        report["run_id"],
        report["round"]["token_sha256"],
        "private",
        str(tmp_path),
    ):
        assert private not in json.dumps(result)
    assert board.indices == list(range(88))
    assert board.calls == ["MINFO", "IHOLD"] * 2 + ["IHGET"] * 88 + ["MINFO", "IHOLD"]
    prev = board.calls.copy()
    with pytest.raises(FileExistsError):
        _recover(ep, report, dest)
    assert prev == board.calls


@pytest.mark.parametrize("index", [0, 38, 87])
def test_retry_only_the_damaged_block_and_then_its_truncated_repeat(tmp_path, index):
    ep, doc, out = _case(tmp_path)
    ep.wire.fault = "repair"
    ep.wire.target = index
    result = _recover(ep, doc, out)
    assert ep.wire.indices == [*range(index), index, index, *range(index, 88)]
    assert result["damaged_blocks"] == 1
    assert result["retried_indices"] == [index, index]
    assert result["retries"] == 2
    assert (out / "retained.iq8").read_bytes() == ep.wire.raw


@pytest.mark.parametrize(
    "fault", ["tag", "wrong", "short_write", "rejected", "unplug", "corrupt", "absent"]
)
def test_unrecoverable_fault_preserves_only_confirmed_prefix(tmp_path, fault):
    ep, doc, out = _case(tmp_path)
    board = ep.wire
    board.fault = fault
    with pytest.raises((ValueError, OSError)):
        _recover(ep, doc, out)
    assert board.indices == [0, 1] + [2] * (3 if fault in ("absent", "corrupt") else 1)
    assert {p.name for p in out.iterdir()} == {"failure.json", "partial.iq8"}
    prefix = board.raw[:8192]
    assert (out / "partial.iq8").read_bytes() == prefix
    failed = json.loads((out / "failure.json").read_bytes())
    assert failed["prefix_sha256"] == digest(prefix) and failed["stage"] == "blocks"
    assert not failed["released"] and "private" not in json.dumps(failed)


@pytest.mark.parametrize(
    "fault", ["boot", "idle", "initial_crc", "observed_crc", "drained_bit"]
)
def test_hold_and_mode_rejection_before_request(tmp_path, fault):
    ep, doc, out = _case(tmp_path)
    ep.wire.fault = fault
    with pytest.raises(ValueError):
        retained.probe(ep, doc)
    assert not ep.wire.indices and not out.exists()


@pytest.mark.parametrize("fault", ["after", "body", "prior_sha"])
def test_full_segment_check_and_second_hold_required(tmp_path, fault):
    ep, doc, out = _case(tmp_path, verified=True)
    if fault == "after":
        ep.wire.after = "PARTIAL"
    elif fault == "body":
        ep.wire.fault = "body"
    else:
        doc["round"]["receivers"][ep.identity.mac]["sha256"] = "f" * 64
    with pytest.raises(ValueError):
        _recover(ep, doc, out)
    assert ep.wire.indices == list(range(88))
    assert not (out / "retained.iq8").exists() and not (out / "evidence.json").exists()
    assert json.loads((out / "failure.json").read_bytes())["stage"] == (
        "after" if fault == "after" else "verify"
    )


def test_untrusted_context_is_rejected_before_any_board_access(tmp_path):
    ep, doc, out = _case(tmp_path)
    mac = ep.identity.mac
    trial = doc["round"]
    rx = trial["receivers"][mac]
    for source, key, value in [
        (doc, "restored", True),
        (doc, "recovery_deferred", False),
        (doc["plan"], "retained_bench", False),
        (doc["switch"][mac]["observed"], "idle", False),
        (doc["switch"][mac], "status", "pending"),
        (trial, "round_no", 0),
        (trial, "round_no", True),
        (trial, "run_id", "a" * 32),
        (trial, "sent", 1),
        (trial["members"], mac, "f" * 16),
        (rx, "anchor", False),
        (rx, "receipt", rx["receipt"].replace("179456", "163840")),
        (rx, "receipt", rx["receipt"].replace("check 1", "check 0")),
        (rx, "receipt", rx["receipt"][:-1]),
    ]:
        original = source[key]
        source[key] = value
        with pytest.raises(ValueError):
            _recover(ep, doc, out)
        source[key] = original
    for bad in [
        replace(ep, model="S31"),
        replace(ep, identity=replace(ep.identity, boot="7" * 16)),
    ]:
        with pytest.raises(ValueError):
            retained.probe(bad, doc)
    assert not ep.wire.calls and not out.exists()


def test_expired_lease_never_authorizes_further_commands(tmp_path):
    ep, doc, out = _case(tmp_path)
    with pytest.raises(PermissionError):
        retained.recover(ep, doc, out, allowed=lambda: False)
    assert not out.exists() and not ep.wire.calls
    with pytest.raises(PermissionError):
        retained.recover(ep, doc, out, allowed=lambda: len(ep.wire.indices) < 2)
    assert ep.wire.indices == [0, 1] and ep.wire.calls[-1] == "IHGET"
    assert not (out / "evidence.json").exists()


def test_lease_timeout_is_not_a_missing_block(tmp_path):
    ep, doc, out = _case(tmp_path)
    healthy = True

    def allowed():
        nonlocal healthy
        if ep.wire.indices and healthy:
            healthy = False
            raise TimeoutError
        return True

    with pytest.raises(PermissionError):
        retained.recover(ep, doc, out, allowed=allowed)
    assert ep.wire.indices == [0]
    assert ep.wire.calls == ["MINFO", "IHOLD", "IHGET"]


def test_storage_failure_records_only_diagnostic_prefix(tmp_path, monkeypatch):
    ep, doc, out = _case(tmp_path)
    prior = json.dumps(doc)

    def disk_fault(self, path, end):
        raise OSError

    monkeypatch.setattr(retained.BlockAssembler, "save", disk_fault)
    with pytest.raises(OSError):
        _recover(ep, doc, out)
    assert json.dumps(doc) == prior
    assert not (out / "evidence.json").exists()
    assert (out / "partial.iq8").read_bytes() == ep.wire.raw
    assert json.loads((out / "failure.json").read_bytes())["stage"] == "persist"
