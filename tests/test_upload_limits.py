"""Drain deadlines must also cover the gap between readout and Hub sealing."""

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_readout import Board

from csi_lab.agent import Agent, Upload
from csi_lab.frames import Frame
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
