"""Isolated two-host test bench. No hardware or production configuration."""

import json
import shutil
import socket
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import bench_range as bench
import pytest
from fastapi.testclient import TestClient
from test_hub import hub as hub_fixture

from csi_lab.nodes import node_app

hub = hub_fixture


def test_slow_ack_is_only_after_remote_commit_and_removed_on_exit(monkeypatch):
    events = []
    out = {}

    def receive(store, binding):
        events.append(binding.node_id)
        return "committed"

    monkeypatch.setattr(bench.archive, "receive", receive)
    monkeypatch.setattr(bench.time, "sleep", events.append)
    with ExitStack() as stack:
        bench.delay_ack(stack, "remote", out)
        for node in ("remote", "local"):
            result = bench.archive.receive(None, SimpleNamespace(node_id=node))
            assert result == "committed"
    assert bench.archive.receive is receive
    assert events == ["remote", 0.45, "local"] and out["delayed_acks"] == 1


def link(fid, node, port):
    return {
        "firmware_id": fid,
        "links": [
            {
                "node_id": node,
                "available": True,
                "path": "usb",
                "port": port,
                "node_name": node,
            }
        ],
    }


@pytest.mark.parametrize("rx", [0, 1])
def test_verify_two_host_assignment_before_trial(rx):
    boards = [
        link(rx, "MiniHost", "COM4"),
        link(2, "PC-A", "COM8"),
        link(1 - rx, "PC-A", "COM9"),
    ]
    assignments = bench.verify_locations(boards, "PC-A", "MiniHost", rx)
    assert assignments["AB"[rx]]["host"] == "MiniHost"
    assert assignments["AB"[1 - rx]]["host"] == "PC-A"
    assert assignments["tx"]["port"] == "COM8"
    with pytest.raises(RuntimeError, match="未试发"):
        bench.verify_locations(boards, "PC-A", "MiniHost", 1 - rx)
    with pytest.raises(RuntimeError, match="未试发"):
        bench.verify_locations(boards[:-1], "PC-A", "MiniHost", rx)
    boards[0]["links"].append(boards[-1]["links"][0])
    with pytest.raises(RuntimeError, match="未试发"):
        bench.verify_locations(boards, "PC-A", "MiniHost", rx)


@pytest.mark.skipif(not shutil.which("openssl"), reason="local OpenSSL required")
def test_temporary_link_excludes_private_key_and_expires_on_exit(hub, capsys):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with ExitStack() as stack:
        node = stack.enter_context(
            TestClient(
                node_app(hub.app.state.store), base_url="https://localhost/node/v1/"
            )
        )
        key = bench.remote_link(stack, hub, node, port)
        handoff = Path(capsys.readouterr().out.split("only): ")[1].splitlines()[0])
        with ZipFile(handoff) as bundle:
            assert set(bundle.namelist()) == {"hub.pem", "node.json"}
            assert b"PRIVATE KEY" not in bundle.read("hub.pem")
            record = json.loads(bundle.read("node.json"))
            assert record["url"] == f"https://127.0.0.1:{port}"
            assert record["node_id"] == key
        assert not bench.checked(hub.get("nodes"))["items"][0]["revoked_at"]
    assert not handoff.exists()
    assert bench.checked(hub.get("nodes"))["items"][0]["revoked_at"]
