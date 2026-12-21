"""Two independent clients exercising the Hub control protocol without serial devices."""

import time
from contextlib import ExitStack
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked, create_plans

from csi_lab.board_info import parse_info
from csi_lab.frames import Frame, pack
from csi_lab.nodes import node_app
from csi_lab.store import uid

hub = hub_fixture


def info_reply(fid, boot="0011223344556677"):
    return f"@CAP 1 {fid} 123456789ab{fid} 0.5.0 0011223344556677 {boot} 3456 1 8388608 1228 4 3 3f1ff usb,ethernet,air,cache 1 |Dec 21 2026 10:20:00".encode()


def info(fid, boot="0011223344556677"):
    return parse_info(info_reply(fid, boot), fid)


class Node:
    def __init__(self, hub, stack, name, firmware_ids, readout=3):
        self.c = stack.enter_context(
            TestClient(
                node_app(hub.app.state.store), base_url="https://localhost/node/v1/"
            )
        )
        invitation = checked(
            hub.post(
                "access/invitations",
                headers=headers(uid()),
                json={"kind": "node", "name": name},
            )
        )
        creds = checked(
            self.c.post(
                "pair", json={"protocol": 1, "name": name, "code": invitation["code"]}
            )
        )
        self.c.headers["Authorization"] = "Bearer " + creds["token"]
        self.peer = {"node_id": creds["node_id"], "node_instance_id": uid()}
        boards = [
            {
                "firmware_id": i,
                "info": info(i),
                "hardware_id": f"serial-{i}",
                "port": f"COM{i}",
            }
            for i in firmware_ids
        ]
        hello = checked(
            self.c.post(
                "hello",
                json={
                    **self.peer,
                    "driver": "test",
                    "protocol": 1,
                    "devices": boards,
                    **({"readout_protocol": readout} if readout is not None else {}),
                },
            )
        )
        assert hello["readout_protocol"] == 3
        self.peer["hub_epoch"] = hello["hub_epoch"]
        self.no = 0

    def poll(self):
        return checked(
            self.c.post("exchange", json={**self.peer, "last_command_no": self.no})
        )["commands"]

    def get(self, kind, stage=""):
        for _ in range(80):
            result = self.poll()
            if result:
                cmd = result[0]
                assert (cmd["type"], cmd["stage"]) == (kind, stage), cmd
                assert cmd["command_no"] == self.no + 1
                return cmd
            time.sleep(0.055)
        raise AssertionError(kind)

    def reply(self, cmd, state):
        p = cmd["payload"]
        boards = {
            r: {
                **p["devices"][r],
                "channel": p["config"]["channel"],
                "mode_id": p["config"]["mode_id"],
            }
            for r in p["assigned_roles"]
        }
        data = {
            **self.peer,
            "command_no": cmd["command_no"],
            "ok": True,
            "evidence": {
                "state": state,
                "config_hash": p["config_hash"],
                "frame_epoch": p["frame_epoch"],
                "boards": boards,
            },
        }
        url = "commands/" + cmd["command_id"] + "/ack"
        checked(self.c.put(url, json=data))
        checked(self.c.put(url, json=data))
        # A concurrent heartbeat can still carry the pre-ACK cursor.
        assert self.poll() == []
        self.no += 1

    def upload(self, cmd):
        role, item = next(iter(cmd["payload"]["assigned_items"].items()))
        url = f"runs/{cmd['run_id']}/items/{item}/"
        h = {
            "X-Package-ID": cmd["payload"]["package_id"],
            "X-Node-Instance": self.peer["node_instance_id"],
            "X-Hub-Epoch": self.peer["hub_epoch"],
            "X-Session-ID": cmd["session_id"],
            "X-Generation": str(cmd["generation"]),
            "X-Frame-Epoch": str(cmd["frame_epoch"]),
        }
        chunk = pack(
            [
                Frame(
                    i,
                    i,
                    i * 10000,
                    0,
                    None,
                    4,
                    1,
                    0,
                    0,
                    -54,
                    None,
                    bytes([1, 2 if role == "A" else 3]) * 245,
                )
                for i in range(100)
            ]
        )
        checked(
            self.c.put(
                url + "chunks/0",
                content=chunk,
                headers={
                    **h,
                    "Content-Type": "application/octet-stream",
                    "X-Content-SHA256": sha256(chunk).hexdigest(),
                },
            )
        )
        checked(
            self.c.put(
                url + "end",
                headers=h,
                json={
                    "chunk_count": 1,
                    "record_count": 100,
                    "last_seq": 99,
                    "last_tx_us": 990000,
                    "crc_errors": 0,
                    "drops": 0,
                    "end_reason": "complete",
                },
            )
        )


def wait(hub, path, state):
    for _ in range(60):
        r = checked(hub.get(path))
        if r["state"] == state:
            return r
        time.sleep(0.05)
    raise AssertionError(r)


@pytest.mark.parametrize("lost", [False, "before", "after"])
def test_distributed(hub, lost):
    with ExitStack() as stack:
        a = Node(hub, stack, "PC-A", [0, 2])
        _, tasks = create_plans(hub)
        task = tasks[0]
        args = {"task_id": task["task_id"], "task_version": 2}
        assert hub.post("sessions/preflight", json=args).status_code == 409
        b = Node(hub, stack, "MiniHost", [1])
        checked(hub.post("sessions/preflight", json=args))
        s = checked(hub.post("sessions", headers=headers(uid()), json=args))
        sid = s["session_id"]
        assert (
            hub.post("sessions", headers=headers(uid()), json=args).status_code == 409
        )
        for node in (a, b):
            node.reply(node.get("configure"), "configured")
        ready = wait(hub, "sessions/" + sid, "ready")
        row = Frame(
            0, 42, 10000, 0, None, 4, 1, 0, 0, -39, -95, b"\x03\x04" * 245
        ).wire()
        batch = {
            **a.peer,
            "role": "A",
            "frames": [row],
            "first": 1,
            "session_id": sid,
            "generation": s["generation"],
            "frame_epoch": s["frame_epoch"],
            "run_id": None,
        }
        assert a.c.post("live", json={**batch, "role": "B"}).status_code == 403
        assert a.c.post("live", json={**batch, "frame_epoch": 0}).status_code == 409
        assert a.c.post("live", json={**batch, "frames": [[1]]}).status_code == 422
        for i in (1, 1, 4):
            checked(a.c.post("live", json={**batch, "first": i}))
        live = checked(hub.get(f"sessions/{sid}/live?role=A&after=0"))
        assert live["frames"] == [row, row] and live["display_gap"]
        assert not checked(hub.get(f"sessions/{sid}/live?role=B"))["frames"]
        plan = task["plan_version_id"]
        station = checked(hub.get(f"plans/{plan}/stations"))["items"][0]
        data = {
            "session_id": sid,
            "generation": s["generation"],
            "plan_version_id": plan,
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [{"role": r, "source": "planned"} for r in "AB"],
            },
            "reason": "首次",
            "capture": {"target_count": 100, "settle_ms": 3000},
        }
        url = "stations/" + station["station_id"] + "/runs"
        run = checked(hub.post(url, json=data, headers=headers(uid())))
        assert hub.post(url, json=data, headers=headers(uid())).status_code == 409
        status = "runs/" + run["run_id"]
        for node in (a, b):
            cmd = node.get("prepare")
            assert cmd["payload"]["assigned_items"] == {}
            node.reply(cmd, "prepared")
        ac = a.get("trigger", "listen")
        assert a.c.post("live", json=batch).status_code == 409
        assert not checked(hub.get(f"sessions/{sid}/live?role=A"))["frames"]
        a.reply(ac, "listening")
        bc = b.get("trigger", "listen")
        assert not a.poll()
        if lost == "before":
            with hub.app.state.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE node SET last_seen_at=0 WHERE node_id=?",
                    (b.peer["node_id"],),
                )
            record = wait(hub, status, "interrupted")
            assert record["status"] == "incomplete"
            assert not a.poll()
            return
        b.reply(bc, "listening")
        tx = a.get("trigger", "transmit")
        assert a.poll()[0]["command_id"] == tx["command_id"]
        a.reply(tx, "started")
        a.upload(ac)
        assert checked(hub.get(status))["matched"] == 0
        if lost == "after":
            with hub.app.state.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE node SET last_seen_at=0 WHERE node_id=?",
                    (b.peer["node_id"],),
                )
            interrupted = wait(hub, status, "interrupted")
            assert interrupted["status"] == "incomplete"
            assert interrupted["items"][0]["record_count"] == 100
            assert interrupted["items"][1]["missing_reason"] == "MISSING_END"
            return
        b.upload(bc)
        for node in (a, b):
            node.reply(node.get("drain"), "drained")
        final = wait(hub, status, "completed")
        assert final["matched"] == 100 and final["status"] == "pending_review"
        checked(
            hub.post(
                f"sessions/{sid}/stop",
                headers=headers(uid(), ready["version"]),
                json={"generation": s["generation"]},
            )
        )
        for node in (a, b):
            node.reply(node.get("stop"), "stopped")
        wait(hub, "sessions/" + sid, "closed")
