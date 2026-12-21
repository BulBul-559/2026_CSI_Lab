"""Maximum cache window, fallback PSRAM capacity and shared Tx bridge."""

import json
import time
from types import SimpleNamespace

from test_hub import hub as hub_fixture
from test_plans import checked, setup_job

from csi_lab import coordinator
from csi_lab.agent import Agent
from csi_lab.board import Driver
from csi_lab.capacity import cache_duration_ms, cache_slots, drain_timeout_ms

hub = hub_fixture


def test_cache_boundaries(hub):
    job, args = setup_job(hub, True)
    assert checked(hub.get("capabilities"))["cache_limit"] == 1024
    args["capture"] = {"target_count": 1024}
    path = f"jobs/{job['job_id']}/task-preview"
    assert checked(hub.post(path, json=args))["matrix"][0]["error"] is None
    assert cache_slots(1024) == 1228
    assert cache_duration_ms(100, 10000, 128) == 1240
    assert cache_duration_ms(1024, 100000, 1228) == 122840
    assert drain_timeout_ms(1024, 2) > drain_timeout_ms(1024, 1) > 120000


def test_cache_waits_for_peer_and_handles_small_cache(monkeypatch):
    def prep(cap):
        return {
            "type": "prepare",
            "stage": "",
            "result": json.dumps(
                {"evidence": {"boards": {"A": {"cache_capacity": cap}, "tx": {}}}}
            ),
        }

    commands = [prep(1228), {"stage": "transmit", "answered_at": 1000}]
    monkeypatch.setattr(coordinator, "now", lambda: 13319)
    assert not coordinator.cache_ready(commands, 1024, 10000)
    monkeypatch.setattr(coordinator, "now", lambda: 13320)
    assert coordinator.cache_ready(commands, 1024, 10000)
    commands.append(prep(128))
    monkeypatch.setattr(coordinator, "now", lambda: 2320)
    assert coordinator.cache_ready(commands, 128, 10000)


def test_drain_queries_each_lane_before_range_but_never_on_abort(monkeypatch):
    calls = []
    clock = iter(range(100))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    bridge = Driver([])
    bridge.tx = 2
    bridge.c = {"gen": 123}
    bridge.lab = SimpleNamespace(ports={2: None})
    bridge.halt = lambda: None
    status = {
        "0": {"capacity": 1228, "count": 1228},
        "1": {"capacity": 1228, "count": 1024},
    }
    bridge.burst = SimpleNamespace(
        status=status,
        inspect=lambda i, alive: calls.append(i) or status[str(i)],
    )

    def stream(reader, buffered, capacities, pressure):
        assert buffered == {"A": (0, 1228), "B": (1, 1024)}
        assert capacities == {"A": 1228, "B": 1228}
        calls.append("stream")
        return ()

    monkeypatch.setattr("csi_lab.board.Reader.stream", stream)
    command = {
        "type": "drain",
        "payload": {
            "assigned_items": {"A": "a", "B": "b"},
            "devices": {"A": {"firmware_id": 0}, "B": {"firmware_id": 1}},
        },
    }
    result = bridge.drain(command, lambda block: None, lambda: True)
    assert result == {"A": {"cache_count": 1228}, "B": {"cache_count": 1024}}
    assert calls == [0, 1, "stream"]
    calls.clear()
    bridge.drain({**command, "type": "abort"}, lambda _: None, lambda: True)
    assert not calls


def test_cancel_interrupts_range_and_seals_partial():
    replies = []
    ends = []

    def drain(command, append, alive):
        if command["type"] == "drain":
            agent.revoked.add("run")
            alive()
            raise AssertionError("did not interrupt RANGE")
        return {}

    driver = SimpleNamespace(drain=drain, close=lambda: None)
    agent = Agent(lambda path, data, method: replies.append(data), "pc", [], driver)
    agent.active_run = "run"
    agent.session = agent.allowed = "test"
    end = agent.expires = time.monotonic() + 30
    agent.upload = SimpleNamespace(
        append=lambda _: None, end=lambda meta, why, active: ends.append(why)
    )
    command = {
        "command_no": 1,
        "command_id": "range",
        "run_id": "run",
        "session_id": "test",
        "type": "drain",
        "payload": {"frame_epoch": 1, "config_hash": "cfg"},
    }
    agent.perform(command, end)
    assert agent.last == 1 and not replies
    agent.perform(
        {**command, "command_no": 2, "command_id": "cancel", "type": "abort"}, end
    )
    assert ends == ["cancelled"]
    assert replies[0]["ok"] and replies[0]["evidence"]["state"] == "aborted"
