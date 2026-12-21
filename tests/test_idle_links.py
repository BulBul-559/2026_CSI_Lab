"""Serial identity, read-only RJ45 verification and node retry. No hardware used."""

import json
from types import SimpleNamespace

import pytest

from csi_lab import agent, board, presence


def test_idle_heartbeat_and_active_query(monkeypatch):
    log = []

    def reply(cmd):
        log.append(cmd)
        nonce = cmd.split()[-1]
        return f"@PRES 0 {nonce} 101\n@LAB 2 0 11 0 0 0 0 34000 0\n".encode()

    port = SimpleNamespace(exchange=reply, close=lambda: None)
    monkeypatch.setattr(presence, "Ethernet", lambda: port)
    links = [
        {"path": "cache", "firmware_id": 0},
        {"path": "air", "firmware_id": 0},
        {"path": "ethernet", "firmware_id": 2, "port": "test"},
    ]
    assert presence.poll(links)[0]["result"] == "heartbeat"
    assert log == ["PRES 0 0"]
    assert presence.poll(links, True)[0]["result"] == "reply"
    assert len(log) == 2 and log[1].startswith("PRES 0 ") and log[1] != log[0]
    port.exchange = lambda cmd: b"@PRES 0 0 -1\n@LAB 2 0 11 0 0 0 0 34000 0\n"
    assert presence.poll(links)[0]["result"] == "timeout"
    assert presence.poll(links[:2])[0]["result"] == "no_bridge"


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (b"@LAB 2 0 11 0 0 0 0 34000 999\n", "up"),
        (b"@LAB 0 0 11 0 0 0 0 34000 999\n", "no_reply"),
        (b"@LAB 2 4 11 0 0 0 0 34000 999\n", "no_reply"),
        (b"unexpected", "no_reply"),
        (None, "no_reply"),
    ],
)
def test_readonly_info(monkeypatch, response, expected):
    commands = []

    def request(cmd):
        commands.append(cmd)
        if response is None:
            raise TimeoutError
        return response

    mock = SimpleNamespace(exchange=request, close=lambda: commands.append("closed"))
    monkeypatch.setattr(board, "Ethernet", lambda: mock)
    assert board.ethernet_status() == expected
    assert commands == ["INFO", "closed"]


def test_node_resumes_without_replaying_capture(tmp_path, monkeypatch):
    creds = tmp_path / "node.json"
    creds.write_text(
        json.dumps(
            {
                "node_id": "node-a",
                "name": "local",
                "url": "https://localhost",
                "token": "dummy",
            }
        )
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "agent",
            "--ids",
            "0",
            "2",
            "--cache",
            "0",
            "--auto-paths",
            "--url",
            "https://localhost",
            "--name",
            "local",
            "--credentials",
            str(creds),
        ],
    )
    monkeypatch.setattr(
        agent, "Endpoint", lambda *_: SimpleNamespace(call=lambda *_: None)
    )
    monkeypatch.setattr(agent, "scan_links", lambda _: {"devices": []})
    calls = []

    def after_timeout(worker):
        assert not worker.session and not worker.active_run
        calls.append(worker.peer["node_instance_id"])
        if len(calls) == 1:
            raise TimeoutError("read timed out")
        if len(calls) == 2:
            raise agent.Rejected("STALE_INSTANCE")

    monkeypatch.setattr(agent.Agent, "run", after_timeout)
    monkeypatch.setattr(agent.time, "sleep", lambda _: None)
    agent.main()
    assert len(set(calls)) == 3
