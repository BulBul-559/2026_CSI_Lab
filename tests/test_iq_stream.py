"""Inject ESR2 faults, including transport stop and a stopped disk, without real sockets."""

import json
import os
import threading
from pathlib import Path
from queue import Empty, Queue

import pytest

from csi_lab.hardware.iq_stream import (
    CENTER,
    HEADER,
    PAIRS,
    PAYLOAD,
    RATE,
    RESERVE,
    LatestPreview,
    StreamArchive,
)
from csi_lab.hardware.iq_stream_net import receive
from tools.acceptance.iq_stream import simulate, verify


def frame(first, *, epoch=7, value=3, origin=117):
    return (
        HEADER.pack(b"ESR2", 2, 8, epoch, RATE, first, origin + first // 20)
        + bytes([value]) * PAYLOAD
    )


def archive(path, **kwargs):
    return StreamArchive(path, 7, order="IQ", max_bytes=16 * PAYLOAD, **kwargs)


def test_offline_spool_and_tamper(tmp_path):
    directory = tmp_path / "spool"
    simulate(directory)
    report = verify(directory)
    assert report["gaps"] == 1 and report["reordered"] == 1
    assert report["duplicates"] == 1 and not report["complete"]
    with (directory / "samples.iq8").open("r+b") as handle:
        handle.write(b"\xaa")
    with pytest.raises(ValueError, match="摘要"):
        verify(directory)


@pytest.mark.parametrize(
    "end,complete", [(None, False), (2 * PAIRS, True), (2 * PAIRS + 3, False)]
)
def test_completeness_needs_tail_evidence(tmp_path, end, complete):
    directory = tmp_path / "captured"
    writer = archive(directory)
    writer.feed(frame(PAIRS, value=2))
    writer.feed(frame(0, value=1))
    writer.feed(frame(0, value=1))
    writer.feed(frame(0, epoch=6))
    result = writer.finish(expected_end=end)
    assert result["complete"] == complete
    assert result["other_epoch"] == 1 and result["duplicates"] == 1
    assert result["end_known"] == (end is not None)
    assert result == verify(directory)
    assert (
        directory / "samples.iq8"
    ).read_bytes() == b"\x01" * PAYLOAD + b"\x02" * PAYLOAD
    assert writer.finish() == result
    with pytest.raises(RuntimeError):
        writer.feed(frame(0))


def test_no_packet_alignment_assumption_and_late_packet_never_fills_gap(tmp_path):
    directory = tmp_path / "spool"
    writer = archive(directory, window=1)
    for first in (PAIRS, 2 * PAIRS, 0, 3 * PAIRS + 19):
        writer.feed(frame(first))
    report = writer.finish(expected_end=4 * PAIRS + 19)
    assert verify(directory) == report
    assert report["late"] == 1 and not report["start_known"] and not report["complete"]
    assert report["gaps"] == 2 and report["missing_pairs"] == PAIRS + 19
    assert report["longest_pairs"] == 2 * PAIRS


@pytest.mark.parametrize("bad", [frame(0, value=4), frame(1), frame(PAIRS, origin=999)])
def test_conflicts_stop_before_overwriting_data(tmp_path, bad):
    directory = tmp_path / "spool"
    writer = archive(directory)
    writer.feed(frame(0))
    with pytest.raises(ValueError):
        writer.feed(bad)
    report = writer.finish(expected_end=PAIRS)
    assert not report["complete"] and "error" in report
    assert verify(directory)["recorded_pairs"] == PAIRS


def test_bad_frame_never_fills_a_window(tmp_path):
    writer = archive(tmp_path / "spool")
    writer.feed(b"garbage")
    writer.feed(frame(0)[::-1])
    report = writer.finish()
    assert report["malformed"] == 2 and "error" in report


def test_low_space_and_quota(tmp_path):
    with pytest.raises(OSError, match="余量"):
        archive(tmp_path / "full", free_bytes=lambda _: RESERVE)
    water = iter([10**9, RESERVE])
    writer = archive(tmp_path / "slow", free_bytes=lambda _: next(water))
    with pytest.raises(OSError, match="水位"):
        writer.feed(frame(0))
    assert not writer.finish()["complete"]
    limited = StreamArchive(tmp_path / "quota", 7, max_bytes=PAYLOAD, order="QI")
    limited.feed(frame(0))
    with pytest.raises(OSError, match="上限"):
        limited.feed(frame(PAIRS))
    assert limited.finish()["recorded_pairs"] == PAIRS


@pytest.mark.parametrize("file", ["_raw", "_index"])
def test_failed_payload_sync_can_only_publish_a_failure(tmp_path, monkeypatch, file):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    destination = getattr(writer, file)
    original_sync = os.fsync

    def sync(fd):
        if not destination.closed and fd == destination.fileno():
            raise OSError("spool sync failed")
        original_sync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises(OSError, match="spool sync failed"):
        writer.finish(expected_end=PAIRS)
    assert verify(folder) == writer.report
    assert not writer.report["complete"]
    assert writer.report["finalize_error"] == "spool sync failed"


@pytest.mark.parametrize("fault", ["short", "fsync", "readback", "exists"])
def test_failed_status_is_never_published_or_reused(tmp_path, monkeypatch, fault):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    target = folder / "status.json"
    pending = folder / ".status.json.pending"
    original_open, original_sync = Path.open, os.fsync

    def open_file(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        if path == pending and fault == "short" and handle.writable():
            write = handle.write
            monkeypatch.setattr(handle, "write", lambda data: write(data[:-1]))
        return handle

    def sync(fd):
        if pending.exists():
            assert not target.exists() and not writer.report["complete"]
            assert os.fstat(fd).st_size > 0
            if fault == "fsync":
                raise OSError("status sync failed")
            if fault == "readback":
                os.ftruncate(fd, 1)
        original_sync(fd)

    if fault == "exists":
        target.write_bytes(b"previous evidence")
    else:
        monkeypatch.setattr(Path, "open", open_file)
        monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises(OSError):
        writer.finish(expected_end=PAIRS)
    assert not writer.report["complete"] and writer.report["finalize_error"]
    with pytest.raises(OSError, match="归档未完成"):
        writer.finish()
    assert not pending.exists()
    if fault == "exists":
        assert target.read_bytes() == b"previous evidence"
    else:
        assert not target.exists()
    assert (folder / "samples.iq8").read_bytes() == bytes([3]) * PAYLOAD
    assert json.loads((folder / "index.jsonl").read_bytes())["end_exclusive"] == PAIRS


def test_status_sync_failure_prevents_mode_recovery(tmp_path, monkeypatch):
    from test_iq_capture import Bench

    from tools.acceptance.iq_wired import dual_execute

    lab = Bench(tmp_path, "S31")
    plan = {
        "mac": lab.mac,
        "csi_elf": lab.device.csi_elf,
        "iq_elf": lab.device.iq_elf,
        "stream_bench": True,
    }
    trial = tmp_path / "trial"
    folder = trial / "stream"
    original_sync = os.fsync

    def sync(fd):
        if (folder / ".status.json.pending").exists():
            raise OSError("status sync failed")
        original_sync(fd)

    def capture(local, report, observed, out):
        writer = archive(out / "stream")
        writer.feed(frame(0))
        report["stream"] = writer.finish(expected_end=PAIRS)

    monkeypatch.setattr(os, "fsync", sync)
    result = dual_execute(
        lab.modes.transport, plan, lab.device.boot, trial, stream_capture=capture
    )
    assert result["error"] == "status sync failed"
    assert not result["success"] and not result["restored"]
    assert not (trial / "before-recovery.json").exists()
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1


def test_preview_drops_frames_without_losing_original(tmp_path):
    mailbox = LatestPreview()
    writer = archive(tmp_path / "spool", preview=mailbox, window=1)
    for first in (0, RATE // 4, RATE // 2):
        writer.feed(frame(first))
    mailbox.paused.set()
    writer.feed(frame(RATE))
    report = writer.finish()
    assert report["recorded_pairs"] == 4 * PAIRS
    assert mailbox.take()[0] == RATE // 4 and mailbox.take() is None
    assert report["preview_skipped"] == 1


BOARD = "192.0.2.1"
LOCAL = "192.0.2.2"


class LinkDouble:
    def __init__(self):
        self.frames = Queue()
        self.calls = []
        self.cancel = threading.Event()
        self.speed = 1000
        self.fail = None

    def request(self, board, local, *, op, **options):
        assert board == BOARD and local == LOCAL
        self.calls.append(op)
        if self.fail == op:
            raise TimeoutError(f"{op} lost")
        if op == "start":
            assert options["port"] == 1221
            self.frames.put((frame(0), ("192.0.2.3", 0)))
            self.frames.put((frame(0), (BOARD, 0)))
            self.frames.put((frame(2 * PAIRS), (BOARD, 0)))
            self.cancel.set()
        return {
            "ip": board,
            "product": "ESP-SDR RX",
            "protocol": 2,
            "ethernet_mbps": self.speed,
            "transport": "ethernet" if op == "start" else "idle",
            "epoch": {"status": 5, "configure": 6, "start": 7, "stop": 8}[op],
            "rate": RATE,
            "frequency": CENTER,
            "transport_drops": 0,
            "capture_overruns": 0,
            "ring_drops": PAIRS if op == "stop" else 0,
        }

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def setsockopt(self, *_):
        pass

    def bind(self, addr):
        assert addr == (LOCAL, 0)

    def getsockname(self):
        return LOCAL, 1221

    def settimeout(self, _):
        pass

    def recvfrom(self, _):
        try:
            return self.frames.get(timeout=0.01)
        except Empty:
            raise TimeoutError from None

    def run(self, path):
        return receive(
            BOARD,
            LOCAL,
            path,
            10,
            order="IQ",
            cancel=self.cancel,
            request=self.request,
            socket_factory=lambda *_: self,
        )


def test_cancel_stops_board_and_drains_final_packets(tmp_path):
    link = LinkDouble()
    result = link.run(tmp_path / "stream")
    assert link.calls == ["status", "configure", "start", "stop"]
    assert result["recorded_pairs"] == 2 * PAIRS and not result["end_known"]
    assert not result["complete"] and result["gaps"] == 1
    evidence = result["evidence"]
    assert evidence["cancelled"] and evidence["stop_confirmed"]
    assert (
        evidence["host"]["foreign_packets"] == 1
        and evidence["board_drops"]["ring_drops"] == PAIRS
    )
    assert result == verify(tmp_path / "stream")


def test_no_start_on_bad_link(tmp_path):
    link = LinkDouble()
    link.speed = 100
    with pytest.raises(ValueError, match="千兆"):
        link.run(tmp_path / "stream")
    assert link.calls == ["status"]


def test_lost_start_ack_still_requests_stop(tmp_path):
    link = LinkDouble()
    link.fail = "start"
    with pytest.raises(TimeoutError, match="start lost"):
        link.run(tmp_path / "stream")
    assert link.calls[-1] == "stop"
    status = json.loads((tmp_path / "stream" / "status.json").read_text("utf-8"))
    assert "start lost" in status["error"] and status["evidence"]["stop_confirmed"]


def test_stop_failure_never_claims_success(tmp_path):
    link = LinkDouble()
    link.fail = "stop"
    result = link.run(tmp_path / "stream")
    assert "未确认停止" in result["error"] and not result["evidence"]["stop_confirmed"]
