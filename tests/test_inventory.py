"""Exercise idle inventory, board routing changes and the start-of-run invariant."""

from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from test_control import Node, wait
from test_control import info as board_info
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked, create_plans

from csi_lab import board
from csi_lab.http import Problem
from csi_lab.inventory import apply_paths, compatible
from csi_lab.store import uid

hub = hub_fixture


def scan(node, devices, eth=None):
    payload = {
        **node.peer,
        "last_command_no": node.no,
        "scan": {
            "devices": [{"info": board_info(b["firmware_id"]), **b} for b in devices],
            "ethernet": eth,
        },
    }
    checked(node.c.post("exchange", json=payload))


TX = {"firmware_id": 2, "hardware_id": "usb-2", "port": "COM8"}
ETH = {
    "firmware_id": 2,
    "hardware_id": "ethernet-2",
    "port": "169.254.195.90",
    "path": "ethernet",
}
A = {"firmware_id": 0, "hardware_id": "usb-0", "port": "COM13"}
CACHE = {
    "firmware_id": 0,
    "hardware_id": "wireless-0",
    "port": "cache-0",
    "path": "cache",
    "cache_capacity": 128,
}


def test_wireless_presence_refresh_and_lease(hub, monkeypatch):
    with ExitStack() as stack:
        node = Node(hub, stack, "PC-A", [2, 0])
        devices = [
            TX,
            CACHE,
            {**CACHE, "port": "air-0", "path": "air", "hardware_id": "air-0"},
        ]

        def update(result, refresh_id=None):
            report = {"firmware_id": 0, "result": result, "via": "COM8"}
            payload = {
                **node.peer,
                "last_command_no": node.no,
                "scan": {
                    "devices": devices,
                    "presence": [report],
                    "refresh_id": refresh_id,
                },
            }
            return checked(node.c.post("exchange", json=payload))

        def read():
            return checked(hub.get("inventory"))

        def state():
            return read()["devices"][0]["state"]

        update("timeout")
        assert state() == "unverified"
        update("timeout")
        assert state() == "offline"
        update("heartbeat")
        assert state() == "verified"
        token = checked(hub.post("inventory/refresh", json={}, headers=headers(uid())))[
            "pending"
        ][node.peer["node_id"]]
        assert update("heartbeat")["refresh_id"] == token
        assert not update("reply", token)["refresh_id"]
        assert read()["nodes"][0]["completed_refresh"] == token
        update("timeout")
        assert state() == "verified"
        update("timeout")
        assert state() == "offline"
        update("reply")
        assert state() == "verified"
        update("no_bridge")
        assert state() == "offline"
        update("reply")
        stamp = read()["at"]
        with hub.app.state.store.transaction(True) as cx:
            cx.execute("UPDATE node SET last_seen_at=?", (stamp + 6500,))
        monkeypatch.setattr("csi_lab.inventory.now", lambda: stamp + 6500)
        assert state() == "offline"


def test_wired_loss_invalidates_cached_heartbeats_across_relays(hub, monkeypatch):
    with ExitStack() as stack:
        _, plans = create_plans(hub)
        req = {"task_id": plans[0]["task_id"], "task_version": 2}
        main = Node(hub, stack, "PC-A", [2, 0])
        other = Node(hub, stack, "MiniHost", [1])
        b = {"firmware_id": 1, "hardware_id": "usb-1", "port": "COM9"}
        scan(main, [TX, A])
        stamp = checked(hub.get("inventory"))["at"]
        monkeypatch.setattr("csi_lab.nodes.now", lambda: stamp)
        monkeypatch.setattr("csi_lab.inventory.now", lambda: stamp)

        def update(node, bridge, result, age=0):
            payload = {
                **node.peer,
                "last_command_no": node.no,
                "scan": {
                    "devices": [
                        {**bridge, "info": board_info(bridge["firmware_id"])},
                        {**CACHE, "cache_fallback": True, "info": board_info(0)},
                    ],
                    "presence": [
                        {
                            "firmware_id": 0,
                            "result": result,
                            "age_ms": age,
                            "via": bridge["port"],
                        }
                    ],
                },
            }
            checked(node.c.post("exchange", json=payload))
            return checked(hub.get("inventory"))["devices"][0]

        assert update(other, b, "reply")["state"] == "detected"
        stamp += 100
        # Reproduce the cached 1073 ms heartbeat on the first USB-free scan.
        dev = update(main, TX, "heartbeat", 1073)
        assert dev["state"] == "unverified"
        assert len(dev["links"]) == 2
        assert all(link["presence"]["awaiting_wireless"] for link in dev["links"])
        assert (
            hub.post("sessions/preflight", json=req).json()["error"]["code"]
            == "DEVICE_OFFLINE"
        )
        stamp += 1200
        assert update(main, TX, "heartbeat", 2273)["state"] == "unverified"
        # Delay between reading the relay and reporting can skew estimated age.
        assert update(main, TX, "heartbeat", 1100)["state"] == "unverified"
        stamp += 2000
        assert update(main, TX, "timeout")["state"] == "unverified"
        assert update(main, TX, "timeout")["links"][0]["state"] == "offline"
        changed = {**TX, "firmware": "updated description"}
        link = update(main, changed, "timeout")["links"][0]
        assert link["state"] == "offline" and link["presence"]["misses"] == 3
        assert hub.post("sessions/preflight", json=req).status_code == 409
        assert update(main, TX, "heartbeat", 100)["state"] == "verified"
        assert (
            checked(hub.post("sessions/preflight", json=req))["devices"]["A"]["port"]
            == "cache-0"
        )
        scan(main, [TX, A])
        stamp += 100
        assert update(main, TX, "reply")["state"] == "verified"
        assert update(main, TX, "timeout")["state"] == "verified"
        scan(main, [TX, A])
        assert (
            checked(hub.post("sessions/preflight", json=req))["devices"]["A"]["port"]
            == "COM13"
        )


def test_inventory(hub):
    with ExitStack() as stack:
        a = Node(hub, stack, "PC-A", [2, 0])
        b = Node(hub, stack, "MiniHost", [1])
        scan(a, [TX, ETH, A], "up")
        info = checked(hub.get("inventory"))
        assert len(info["nodes"]) == 2
        assert info["nodes"][0]["ethernet"] == "up"
        assert info["devices"][0]["state"] == "detected"
        assert info["devices"][1]["state"] == "unverified"
        assert [l["path"] for l in info["devices"][2]["links"]] == ["usb", "ethernet"]
        assert "token_hash" not in str(info)
        args = {
            "devices": {
                "tx_device_id": info["devices"][2]["device_id"],
                "tx_path": "ethernet",
                "rx": [{"role": "A", "device_id": info["devices"][0]["device_id"]}],
            },
            "option": {"channel": 11, "mode_id": 4},
        }
        checked(hub.post("sessions/preflight", json=args))
        scan(a, [TX, A], "no_reply")
        assert (
            hub.post("sessions/preflight", json=args).json()["error"]["code"]
            == "PATH_MISMATCH"
        )
        args["devices"]["tx_path"] = "usb"
        scan(a, [TX])
        assert (
            hub.post("sessions/preflight", json=args).json()["error"]["code"]
            == "DEVICE_OFFLINE"
        )
        scan(a, [TX, A])
        scan(b, [{**CACHE, "cache_fallback": True}])
        checked(hub.post("sessions/preflight", json=args))
        scan(b, [CACHE])
        assert checked(hub.get("inventory"))["devices"][0]["state"] == "conflict"
        assert (
            hub.post("sessions/preflight", json=args).json()["error"]["code"]
            == "DEVICE_CONFLICT"
        )
        with hub.app.state.store.transaction(True) as cx:
            cx.execute(
                "UPDATE node SET last_seen_at=0 WHERE node_id=?", (b.peer["node_id"],)
            )
        assert not checked(hub.get("inventory"))["nodes"][1]["online"]
        checked(hub.post("sessions/preflight", json=args))


def test_cached_session_for_usb_plan(hub):
    with ExitStack() as stack:
        _, plans = create_plans(hub)
        task = plans[0]
        a = Node(hub, stack, "PC-A", [2, 0])
        b = Node(hub, stack, "MiniHost", [1])
        scan(a, [TX, CACHE])
        req = {"task_id": task["task_id"], "task_version": 2}
        profile = checked(hub.post("sessions/preflight", json=req))
        assert profile == checked(
            hub.post(
                "sessions/preflight", json={**req, "connection_paths": {"A": "cache"}}
            )
        )
        assert (
            profile["devices"]["A"]["port"] == "cache-0"
            and profile["config"]["planned_limit"] == 1024
        )
        session = checked(hub.post("sessions", headers=headers(uid()), json=req))
        sid = session["session_id"]
        assert checked(hub.get("inventory"))["devices"][0]["state"] == "unverified"
        # A cable change during an open session must not replace the leased mapping.
        scan(a, [TX, A])
        cmd = a.get("configure")
        p = cmd["payload"]
        assert p["target_count"] == 100
        data = {
            **a.peer,
            "command_no": cmd["command_no"],
            "ok": True,
            "evidence": {
                "state": "configured",
                "config_hash": p["config_hash"],
                "frame_epoch": p["frame_epoch"],
                "boards": {
                    role: {
                        **p["devices"][role],
                        "channel": p["config"]["channel"],
                        "mode_id": 4,
                        "count": 0,
                    }
                    for role in p["assigned_roles"]
                },
            },
        }
        checked(a.c.put("commands/" + cmd["command_id"] + "/ack", json=data))
        a.no += 1
        b.reply(b.get("configure"), "configured")
        ready = wait(hub, "sessions/" + sid, "ready")
        info = checked(hub.get("inventory"))
        assert (
            info["devices"][0]["state"] == "verified"
            and info["devices"][0]["links"][0]["check"]["capacity"] == 128
        )
        assert ready["devices"]["A"]["path"] == "cache"
        plan = task["plan_version_id"]
        site = checked(hub.get(f"plans/{plan}/stations"))["items"][0]
        record = {
            "reason": "现场接法核验",
            "session_id": sid,
            "generation": session["generation"],
            "plan_version_id": plan,
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [{"role": r, "source": "planned"} for r in "AB"],
            },
            "capture": {"target_count": 100, "settle_ms": 3000},
        }
        admitted = checked(
            hub.post("stations/" + site["station_id"] + "/preflight", json=record)
        )
        assert admitted["config_hash"] == profile["config_hash"]
        assert (
            checked(hub.get("tasks/" + task["task_id"]))["radio"]["rx"][0]["path"]
            == "auto"
        )
        checked(
            hub.post(
                "sessions/" + sid + "/stop",
                json={"generation": session["generation"]},
                headers=headers(uid(), ready["version"]),
            )
        )
        for n in (a, b):
            n.reply(n.get("stop"), "stopped")
        wait(hub, "sessions/" + sid, "closed")
        scan(a, [A, TX])
        usb = checked(hub.post("sessions/preflight", json=req))
        assert usb["devices"]["A"]["path"] == "usb"


def test_path_constraints():
    planned = {
        "channel": 11,
        "tx_path": "usb",
        "planned_limit": 5000,
        "rx": [{"device_id": "B", "role": "B", "path": "usb"}],
    }
    new = apply_paths(planned, {"B": "cache"}, 100)
    assert compatible(planned, new)
    assert not compatible(planned, {**new, "channel": 6})
    assert not compatible(planned, {**new, "rx": [{**new["rx"][0], "device_id": "A"}]})
    for paths, count in [
        ({"B": "cache"}, 1025),
        ({"B": "cache", "tx": "air"}, 1),
        ({"A": "cache"}, 1),
    ]:
        with pytest.raises(Problem):
            apply_paths(planned, paths, count)


def test_scan_fallback(monkeypatch):
    serials = {v: k for k, v in board.SERIALS.items()}
    ports = [SimpleNamespace(serial_number=serials[2], device="COM8")]
    monkeypatch.setattr(board.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(board, "ethernet_status", lambda: "no_reply")
    args = SimpleNamespace(
        ids=[0, 2], ethernet=False, cache=[0], air=None, auto_paths=True
    )
    assert [b["port"] for b in board.scan_links(args)["devices"]] == ["cache-0", "COM8"]
    ports.append(SimpleNamespace(serial_number=serials[0], device="COM22"))
    assert board.scan_links(args)["devices"][0]["port"] == "COM22"
    monkeypatch.setattr(board, "ethernet_status", lambda: "up")
    assert [b["path"] for b in board.scan_links(args)["devices"]] == [
        "usb",
        "usb",
        "ethernet",
    ]
    args.auto_paths = False
    assert board.scan_links(args)["devices"][0]["path"] == "cache"
    args.ids = [1]
    assert board.scan_links(args) == {"devices": [], "ethernet": None}
