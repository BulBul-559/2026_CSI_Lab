"""Session routing against actual scans. No access to serial ports or radios."""

from contextlib import ExitStack
from itertools import count
from types import SimpleNamespace

import pytest
from test_control import Node, info_reply
from test_hub import hub as hub_fixture
from test_inventory import scan
from test_plans import checked, create_plans

from csi_lab import agent, board
from csi_lab.inventory import compatible

hub = hub_fixture


def simulated_scan(monkeypatch, usb, ethernet="no_reply", *, ids=(0, 1, 2)):
    ports = [
        SimpleNamespace(device=f"COM{fid}", serial_number=serial)
        for serial, fid in board.SERIALS.items()
        if fid in usb
    ]
    monkeypatch.setattr(board.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(board, "ethernet_status", lambda: ethernet)
    args = SimpleNamespace(
        ids=ids,
        ethernet=False,
        air=None,
        cache=[0, 1],
        auto_paths=True,
    )
    return board.scan_links(args)["devices"]


def observe(hub, tx, *rx):
    devices = checked(hub.get("devices"))["items"]
    assert [d["firmware_id"] for d in devices] == [0, 1, 2]
    return {
        "devices": {
            "tx_device_id": devices[tx]["device_id"],
            "rx": [
                {"role": "AB"[fid], "device_id": devices[fid]["device_id"]}
                for fid in rx
            ],
        },
        "option": {"channel": 11, "mode_id": 4},
    }


@pytest.mark.parametrize("tx,rx", [(0, 1), (1, 0), (2, 0)])
def test_wireless_sender_auto_and_reconnect(monkeypatch, hub, tx, rx):
    # Same API request after plugging in a USB cable, no plan reconfiguration.
    with ExitStack() as stack:
        pc = Node(hub, stack, "PC-A", [rx])
        scan(pc, simulated_scan(monkeypatch, [rx]))
        request = observe(hub, tx, rx)
        profile = checked(hub.post("sessions/preflight", json=request))
        assert profile["devices"]["tx"]["port"] == f"air-{tx}"
        assert profile["config"]["tx_path"] == "air"
        assert profile["config"]["rx"][0]["path"] == "usb"
        assert checked(hub.get("inventory"))["devices"][tx]["state"] == "unverified"
        scan(pc, simulated_scan(monkeypatch, [tx, rx]))
        live = checked(hub.post("sessions/preflight", json=request))
        assert live["config"]["tx_path"] == "usb"
        assert compatible(live["config"], profile["config"])


def test_role_resolves_same_c5_either_way(monkeypatch, hub):
    with ExitStack() as stack:
        pc = Node(hub, stack, "PC-A", [1, 2])
        scan(pc, simulated_scan(monkeypatch, [1, 2], "up"), "up")
        c5 = checked(hub.get("inventory"))["devices"][0]
        assert {l["path"] for l in c5["links"]} == {"air", "cache"}
        sender = checked(hub.post("sessions/preflight", json=observe(hub, 0, 1)))
        assert sender["config"]["tx_path"] == "air"
        receiving = checked(hub.post("sessions/preflight", json=observe(hub, 2, 0)))
        assert receiving["config"]["rx"][0]["path"] == "cache"
        # Only the actual wired claim survives a duplicate automatic fallback.
        Node(hub, stack, "MiniHost", [0])
        assert (
            checked(hub.post("sessions/preflight", json=observe(hub, 0, 1)))["config"][
                "tx_path"
            ]
            == "usb"
        )
        assert (
            checked(hub.post("sessions/preflight", json=observe(hub, 2, 0)))["config"][
                "rx"
            ][0]["path"]
            == "usb"
        )


def test_all_boards_can_exchange_hosts_without_restarting(monkeypatch, hub):
    with ExitStack() as stack:
        names = ["PC-A", "MiniHost"]
        nodes = [Node(hub, stack, name, []) for name in names]
        options = [
            agent.parse_args(
                [
                    "--name",
                    name,
                    "--url",
                    "https://localhost",
                    "--all-boards",
                    "--auto-paths",
                ]
            )
            for name in names
        ]
        request = observe(hub, 2, 0, 1)
        for first, second in [
            ([0, 2], [1]),
            ([1, 2], [0]),
            ([0, 1], [2]),
            ([], [0, 1, 2]),
        ]:
            for node, opts, ids in zip(nodes, options, (first, second), strict=True):
                scan(node, simulated_scan(monkeypatch, ids, ids=opts.ids))
            profile = checked(hub.post("sessions/preflight", json=request))
            for role, fid in (("tx", 2), ("A", 0), ("B", 1)):
                actual = profile["devices"][role]
                owner = nodes[0] if fid in first else nodes[1]
                assert actual["node_id"] == owner.peer["node_id"]
                assert actual["path"] == "usb"


def test_no_bridge_rejected(monkeypatch, hub):
    with ExitStack() as stack:
        pc = Node(hub, stack, "PC-A", [1])
        scan(pc, simulated_scan(monkeypatch, [1]))
        # S31 and C5 A would both be wireless. An unused USB C5 B cannot
        # simultaneously stand in for both ends.
        error = hub.post("sessions/preflight", json=observe(hub, 2, 0))
        assert error.json()["error"]["code"] == "BAD_PATH"
        scan(pc, simulated_scan(monkeypatch, [2]))
        error = hub.post("sessions/preflight", json=observe(hub, 0, 1))
        assert error.json()["error"]["code"] == "PATH_MISMATCH"


def test_existing_plan_uses_second_bridge_without_changing_order(monkeypatch, hub):
    with ExitStack() as stack:
        _, plans = create_plans(hub)
        task = plans[0]
        req = {"task_id": task["task_id"], "task_version": 2}
        Node(hub, stack, "MiniHost", [0])
        pc = Node(hub, stack, "PC-A", [1])
        scan(pc, simulated_scan(monkeypatch, [1]))
        profile = checked(hub.post("sessions/preflight", json=req))
        assert profile["config"]["tx_path"] == "air"
        assert profile["devices"]["B"]["node_id"] == profile["devices"]["tx"]["node_id"]
        assert [r["role"] for r in profile["config"]["rx"]] == ["A", "B"]
        # S31 appearing over RJ45 changes the next session, not the task.
        scan(pc, simulated_scan(monkeypatch, [1], "up"), "up")
        wired = checked(hub.post("sessions/preflight", json=req))
        assert wired["config"]["tx_path"] == "ethernet"
        assert compatible(profile["config"], wired["config"])
        # Legacy task explicitly stored B as USB. With B unplugged, use cache.
        scan(pc, simulated_scan(monkeypatch, [], "up"), "up")
        buffered = checked(hub.post("sessions/preflight", json=req))
        assert buffered["devices"]["B"]["path"] == "cache"
        stored = checked(hub.get("tasks/" + task["task_id"]))
        assert stored["radio"]["rx"][1]["path"] == "usb"
        assert compatible(stored["radio"], buffered["config"])


@pytest.mark.parametrize("busy", [1, 2])
def test_busy_bridge_or_remote_never_receives_cleanup(monkeypatch, busy):
    inventory = simulated_scan(monkeypatch, [1])
    routes = {d["path"]: d for d in inventory if d["firmware_id"] in (1, 2)}
    actions = []
    port = SimpleNamespace(close=lambda: actions.append("close"))
    monkeypatch.setattr(board, "open_port", lambda *_: port)

    def cmd(lab, bridge, line):
        actions.append(line.split()[0])
        fid = bridge if line == "INFO" else int(line.split()[1])
        lab.extra = info_reply(fid)
        if fid == busy:
            lab.extra = lab.extra.replace(b" 1 |", b" 0 |")
        return [bridge, 0]

    monkeypatch.setattr(board.Lab, "cmd", cmd)
    driver = board.Driver(inventory)
    settings = {
        "config": {
            "tx_path": "air",
            "rx": [{"role": "B", "path": "usb"}],
            "channel": 11,
            "mode_id": 4,
            "ltf": "auto",
            "period_us": 10000,
        },
        "devices": {"tx": routes["air"], "B": routes["usb"]},
        "assigned_roles": ["tx", "B"],
        "frame_epoch": 42,
    }
    with pytest.raises(ValueError, match="空闲"):
        driver.configure(settings, observation=True)
    driver.close()
    assert actions == (["INFO", "close"] if busy == 1 else ["INFO", "WHO", "close"])


@pytest.mark.parametrize("bad,secondary", [(0, 0), (1, 0), (0, 2)])
def test_air_needs_valid_preview_before_ready(monkeypatch, bad, secondary):
    inventory = simulated_scan(monkeypatch, [1])
    routes = {d["path"]: d for d in inventory if d["firmware_id"] in (1, 2)}
    actions = []
    clock = count()
    monkeypatch.setattr(
        board,
        "time",
        SimpleNamespace(monotonic=lambda: next(clock) * 0.1, sleep=lambda _: None),
    )
    serial = SimpleNamespace(
        write=lambda msg: actions.append(msg.decode().strip()), close=lambda: None
    )
    monkeypatch.setattr(board, "open_port", lambda *_: serial)

    class Lab:
        def __init__(self):
            self.ports, self.buf, self.crc = {}, {}, {}
            self.extra = b""

        def cmd(self, fid, line):
            assert fid == 1
            actions.append(line.split()[0])
            if line.startswith(("INFO", "WHO")):
                self.extra = info_reply(fid if line == "INFO" else int(line.split()[1]))
            return [fid, 0, 11, 0, 0, 0, 0, 38000, self.gen]

        def read(self, fid, noise):
            assert fid == 1
            return [(1, 5, 4, 490, 11, secondary, -43, bad)]

        def close(self):
            pass

    monkeypatch.setattr(board, "Lab", Lab)
    payload = {
        "config": {
            "tx_path": "air",
            "rx": [{"role": "A", "path": "usb"}, {"role": "B", "path": "usb"}],
            "channel": 11,
            "secondary": 0,
            "mode_id": 4,
            "ltf": "auto",
            "period_us": 10000,
            "fmt": 4,
            "length": 490,
        },
        "devices": {"tx": routes["air"], "B": routes["usb"]},
        "assigned_roles": ["tx", "B"],
        "frame_epoch": 42,
    }
    driver = board.Driver(inventory)
    try:
        if not bad and not secondary:
            reports = driver.configure(payload, observation=True)
            assert reports["tx"]["source"] == "air_csi"
            assert reports["tx"]["bridge"] == 1
        else:
            with pytest.raises(ValueError, match="有效 CSI"):
                driver.configure(payload, observation=True)
        assert actions[:6] == ["INFO", "WHO", "HOME", "AIR", "CFG", "KEEP"]
    finally:
        driver.close()
    assert "HALT" in actions
