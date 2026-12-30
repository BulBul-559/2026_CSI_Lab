"""Serial identity, read-only RJ45 verification and node retry. No hardware used."""

import json
from types import SimpleNamespace

import pytest

from csi_lab import agent, board, board_info, presence


def arguments(*options):
    return agent.parse_args(["--url", "https://localhost", "--name", "test", *options])


def test_board_selection_is_explicit_and_keeps_manual_ids(monkeypatch):
    with pytest.raises(SystemExit):
        arguments()
    with pytest.raises(SystemExit):
        arguments("--all-boards", "--ids", "1")
    all_boards = arguments("--all-boards")
    assert all_boards.ids == sorted(set(board.SERIALS.values())) == [0, 1, 2]
    assert not all_boards.auto_paths
    ports = [
        SimpleNamespace(serial_number=serial, device=f"COM{fid + 5}")
        for serial, fid in board.SERIALS.items()
    ]
    ports.append(SimpleNamespace(serial_number="unknown", device="COM21"))
    monkeypatch.setattr(board.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(
        board, "ethernet_status", lambda: pytest.fail("unexpected S31 query")
    )
    manual = board.scan_links(arguments("--ids", "1"))
    assert [d["port"] for d in manual["devices"]] == ["COM6"]
    monkeypatch.setattr(board, "ethernet_status", lambda: "up")
    links = board.scan_links(all_boards)["devices"]
    assert [d["port"] for d in links] == ["COM5", "COM6", "COM7", board.ETH]
    assert (
        board.scan_links(arguments("--all-boards", "--ethernet"))["devices"][0]["path"]
        == "ethernet"
    )


def test_idle_checks_skip_reassigned_ports(monkeypatch):
    serial = next(s for s, fid in board.SERIALS.items() if fid == 0)
    port = SimpleNamespace(serial_number=serial, device="COM21")
    monkeypatch.setattr(board.list_ports, "comports", lambda: [port])
    monkeypatch.setattr(board, "ethernet_status", lambda: "no_interface")
    args = arguments("--all-boards", "--auto-paths")
    scan = board.scan_links(args)
    assert any(d["path"] == "usb" for d in scan["devices"])
    port.serial_number = "other-application"
    for module in (board_info, presence):
        monkeypatch.setattr(
            module, "open_port", lambda *_: pytest.fail("unrelated port")
        )
    assert all(p["result"] == "bridge_error" for p in presence.poll(scan["devices"]))
    board_info.enrich(scan)
    assert board.scan_links(args)["devices"] == []


def test_empty_registration_then_idle_hotplug(monkeypatch):
    args = arguments("--all-boards")
    ports = [SimpleNamespace(serial_number=None, device="COM8")]
    monkeypatch.setattr(board.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(board, "ethernet_status", lambda: "unsupported")
    seen = []
    opened = []
    exchanges = 0

    def open_known(name, _speed):
        opened.append(name)
        return SimpleNamespace(
            exchange=lambda _: b"@LAB 1 0 11 0 0 0 0 34000 0\n",
            close=lambda: None,
        )

    def call(path, data):
        nonlocal exchanges
        if path == "hello":
            assert data["devices"] == []
            return {
                "hub_epoch": "mock",
                "readout_protocol": 3,
                "accept_scan": True,
                "accept_presence": True,
                "board_info": 1,
            }
        assert path == "exchange"
        exchanges += 1
        assert exchanges <= 15, "idle scan did not report the changed hardware"
        if "scan" in data:
            seen.append([d["port"] for d in data["scan"]["devices"]])
            if len(seen) == 1:
                serial = next(s for s, fid in board.SERIALS.items() if fid == 1)
                ports.append(SimpleNamespace(serial_number=serial, device="COM22"))
            elif len(seen) == 2:
                ports.pop()
            else:
                worker.exit.set()
        return {
            "hub_epoch": "mock",
            "lease_ms": 6000,
            "commands": [],
            "session": None,
            "refresh_id": str(len(seen)),
        }

    monkeypatch.setattr(board_info, "open_port", open_known)
    worker = agent.Agent(
        call,
        "test",
        board.scan_links(args)["devices"],
        scanner=lambda: board.scan_links(args),
        probe=presence.poll,
    )
    worker.run()
    assert seen == [[], ["COM22"], []]
    assert opened == ["COM22"] and not worker.driver.inventory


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
        agent, "Endpoint", lambda *_: SimpleNamespace(call=lambda *_: None, routes=None)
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
