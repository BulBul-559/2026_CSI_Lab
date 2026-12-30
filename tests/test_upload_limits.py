"""Drain deadlines must also cover the gap between readout and Hub sealing."""

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_readout import Board

from csi_lab.agent import Agent, Preview, Upload
from csi_lab.frames import Frame, unpack
from csi_lab.readout import Reader, transfer_stats


def command():
    return {
        "type": "drain",
        "command_no": 1,
        "command_id": "drain",
        "run_id": "r",
        "session_id": "s",
        "generation": 1,
        "frame_epoch": 8,
        "payload": {
            "config_hash": "test",
            "frame_epoch": 8,
            "package_id": "p",
            "assigned_items": {"A": "left", "B": "right"},
        },
    }


def new_upload(call, executor, alive=lambda: True):
    return Upload(
        command(),
        {"node_instance_id": "worker", "hub_epoch": "epoch"},
        call,
        executor,
        alive,
    )


def test_failed_listener_rejects_already_queued_transmission():
    calls = []

    def call(path, data, headers=None, method="POST"):
        if path.endswith("/end"):
            assert calls[0] == "stop" and data["record_count"] == 0
            calls.append(data["end_reason"])
            return {"sealed": True}
        assert path == "commands/abort/ack" and not data["ok"]
        calls.append("negative ack")

    def unplug():
        raise OSError("接收板已断开")

    driver = SimpleNamespace(
        read=unplug,
        close=lambda: calls.append("stop"),
        transmit=lambda n: calls.append("transmit"),
    )
    agent = Agent(call, "pc", [], driver)
    agent.session = agent.allowed = "s"
    agent.active_run = "r"
    agent.expires = time.monotonic() + 15
    agent.upload = new_upload(call, None, agent.alive)
    assert agent.read_session() == {}
    assert agent.session is None and agent.upload is None
    for i, kind in enumerate(("trigger", "drain", "abort"), 1):
        agent.perform(
            {
                **command(),
                "command_no": i,
                "type": kind,
                "command_id": kind,
                "stage": "transmit",
            },
            agent.expires,
        )
    assert agent.last == 3
    assert [value for value in calls if value != "stop"] == [
        "receiver_failed",
        "receiver_failed",
        "negative ack",
    ]


def test_slow_commit_stops_waiting_and_cancels_backlog_on_disconnect():
    entered, release, online = threading.Event(), threading.Event(), threading.Event()
    online.set()
    writes = []

    def call(path, *args):
        writes.append(path)
        entered.set()
        assert release.wait(5)
        return {"next_chunk_no": 1, "next_source_index": 256}

    frame = Frame(0, 0, 0, 0, None, 4, 11, 0, 0, -40, -88, bytes(490)).wire()
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        ThreadPoolExecutor(max_workers=1) as controller,
    ):
        out = new_upload(call, worker, online.is_set)
        try:
            out.append({"A": [frame] * 512, "B": [frame] * 256})
            assert entered.wait(2)
            assert len(out.pending) == 3
            future = controller.submit(out.end, {}, "complete")
            online.clear()
            with pytest.raises(TimeoutError, match="会话"):
                future.result(timeout=1)
            out.close()
            assert all(f.cancelled() for f in out.pending[1:])
        finally:
            release.set()
    assert writes == ["runs/r/items/left/chunks/0"]


def test_command_timeout_during_ack_cannot_finish(monkeypatch):
    pending = Future()
    events = []
    out = new_upload(lambda *args: events.append(args), None)
    out.pending.append(pending)

    def slow_ack(tasks, timeout):
        assert 0 < timeout < 1
        assert tasks == [pending]
        events.append("wait")

    monkeypatch.setattr("csi_lab.agent.wait", slow_ack)
    with pytest.raises(TimeoutError, match="期限"):
        out.end({}, "complete", lambda: not events)
    out.close()
    assert pending.cancelled()
    assert events == ["wait"]


@pytest.mark.parametrize("first_sealed", [False, True])
def test_cancel_at_seal_hands_remaining_lanes_to_abort(first_sealed, monkeypatch):
    calls = []
    pending = Future()

    def call(path, data, headers=None, method="POST"):
        if path.endswith("/end"):
            calls.append((path.split("/")[-2], data["end_reason"]))
            if first_sealed:
                agent.revoked.add("r")
            return {"sealed": True}
        assert path == "commands/abort/ack" and data["ok"]
        assert data["evidence"]["state"] == "aborted"
        calls.append("abort")

    def pause(tasks, timeout):
        assert not first_sealed
        assert tasks == [pending]
        agent.revoked.add("r")
        pending.set_result((0, 1))

    monkeypatch.setattr("csi_lab.agent.wait", pause)
    driver = SimpleNamespace(close=lambda: None, drain=lambda *args: {})
    agent = Agent(call, "pc", [], driver)
    agent.session = agent.allowed = "s"
    agent.active_run = "r"
    agent.expires = time.monotonic() + 15
    agent.upload = new_upload(call, None, agent.alive)
    if not first_sealed:
        agent.upload.pending.append(pending)
    cmd = command()
    agent.perform(cmd, agent.expires)
    assert agent.upload and agent.last == 1
    agent.perform(
        {**cmd, "type": "abort", "command_no": 2, "command_id": "abort"}, agent.expires
    )
    assert calls == [
        ("left", "complete" if first_sealed else "cancelled"),
        ("right", "cancelled"),
        "abort",
    ]
    assert not agent.upload


def test_slow_upload_shrinks_and_recovers_range():
    seen = []
    stats = transfer_stats()
    board = Board()

    def pressure():
        seen.append(stats["current_window"])
        return len(seen) <= 2

    reader = Reader(None, 123, stats, lambda: True, 16, board)
    rows = list(
        reader.stream({"A": (0, 41), "B": (1, 32)}, {"A": 1228, "B": 1228}, pressure)
    )
    assert stats["min_window"] == 4 and stats["shrinks"] == 2
    assert max(seen[2:]) >= 8
    assert stats["retries"] == 0 and len(rows) == stats["frames"] == 73
    for role, n in [("A", 41), ("B", 32)]:
        assert stats["lanes"][role]["prefix"] == n


def test_slow_ack_coalesces_small_blocks_and_keeps_both_raw_streams(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        "csi_lab.agent.time",
        SimpleNamespace(monotonic=lambda: clock.now, monotonic_ns=time.monotonic_ns),
    )
    received = {"left": [], "right": []}
    jobs = []
    sealed = {}

    def call(path, data, headers, method):
        parts = path.split("/")
        role = parts[3]
        if parts[-1] == "end":
            sealed[role] = data
            return {"sealed": True}
        frames = unpack(data)
        assert frames[0].source_index == len(received[role])
        received[role].extend(frames)
        return {
            "next_chunk_no": int(parts[-1]) + 1,
            "next_source_index": len(received[role]),
        }

    def submit(fn, *args):
        job = Future()
        jobs.append((job, fn, args))
        return job

    def release():
        for job, fn, args in jobs:
            job.set_result(fn(*args))
        jobs.clear()

    upload = new_upload(call, SimpleNamespace(submit=submit))
    for batch in range(30):
        clock.now += 0.25
        upload.append(
            {
                role: [
                    Frame(0, i, i * 10000, 0, None, 4, 11, 0, 0, -40, -88, qi).wire()
                    for i in range(batch * 25, (batch + 1) * 25)
                ]
                for role, qi in (("A", b"ab"), ("B", b"cd"))
            }
        )
    # Simulate 7.5 s without a single ACK. The initial partial blocks and
    # two full blocks on each lane are queued, not 60 individual PUTs.
    assert upload.backlogged and len(jobs) == 6
    assert upload.metrics["coalesced"] == 1
    release()
    upload.append({})
    assert not upload.backlogged and len(jobs) == 2
    release()
    upload.end({}, "complete")
    assert upload.metrics["acks"] == 8
    for role, qi in (("left", b"ab"), ("right", b"cd")):
        assert [f.source_index for f in received[role]] == list(range(750))
        assert [f.seq for f in received[role]] == list(range(750))
        assert all(f.qi == qi for f in received[role])
        assert sealed[role]["chunk_count"] == 4
        assert sealed[role]["record_count"] == 750


def test_live_preview_preserves_cursor_over_backpressure_and_recovers(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        "csi_lab.agent.time", SimpleNamespace(monotonic=lambda: clock.now)
    )
    shown = []
    agent = SimpleNamespace(
        peer={},
        showing=None,
        upload=None,
        display=SimpleNamespace(submit=lambda fn, batches: shown.extend(batches)),
    )
    preview = Preview(agent, command())
    preview.append({"A": list(range(14))})
    assert shown[-1]["first"] == 1 and len(shown[-1]["frames"]) == 14
    agent.upload = SimpleNamespace(backlogged=True)
    clock.now += 0.1
    preview.append({"A": list(range(14, 38))})
    assert shown[-1]["first"] == 31 and shown[-1]["frames"] == list(range(30, 38))
    clock.now += 0.1
    preview.append({"A": list(range(38, 48))})
    assert len(shown) == 2
    agent.upload.backlogged = False
    clock.now += 0.3
    preview.append({"A": list(range(48, 68))})
    assert shown[-1]["first"] == 39 and shown[-1]["frames"] == list(range(38, 68))


def test_second_usb_loss_preserves_consumed_rows(monkeypatch):
    from csi_lab.board import Driver

    calls = []

    def read(port, raw):
        if port == 2:
            raise OSError("USB B disconnected")
        return [1, 2, 3]

    monkeypatch.setattr("csi_lab.board.wire_row", lambda f: f)
    driver = SimpleNamespace(
        lab=SimpleNamespace(read=read),
        rx={"A": 1, "B": 2},
        renew=lambda: None,
        close=lambda: calls.append("stop"),
    )
    driver.read = lambda: Driver.read(driver)
    agent = Agent(None, "pc", [], driver)
    agent.session = agent.allowed = "s"
    agent.active_run = "r"
    agent.expires = time.monotonic() + 15
    agent.upload = SimpleNamespace(
        paths={"A": "a", "B": "b"},
        close=lambda: None,
        append=calls.append,
        end=lambda summary, reason, alive: calls.append(reason),
    )
    assert agent.read_session() == {}
    assert calls[:3] == ["stop", {"A": [1, 2, 3]}, "receiver_failed"]
    assert calls.count({"A": [1, 2, 3]}) == 1


def test_broken_port_close_does_not_skip_peer(capsys):
    from csi_lab.hardware.protocol import Lab

    closed = []

    def broken():
        raise OSError("unplugged")

    lab = Lab()
    lab.ports = {
        0: SimpleNamespace(close=broken),
        1: SimpleNamespace(close=lambda: closed.append(1)),
    }
    lab.close()
    assert not lab.ports and closed == [1]
    assert "unplugged" in capsys.readouterr().err
