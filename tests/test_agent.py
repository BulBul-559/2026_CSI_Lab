"""Whole workflow with the production Node event loop and a deterministic board."""

import threading
import time
from contextlib import ExitStack

from fastapi.testclient import TestClient
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked, create_plans

from csi_lab.agent import Agent
from csi_lab.frames import Frame
from csi_lab.nodes import node_app
from csi_lab.store import uid

hub = hub_fixture


class Fake:
    bridge = None

    def configure(self, p, observation):
        self.p = p
        self.sent = False
        return {
            role: {
                **p["devices"][role],
                "channel": p["config"]["channel"],
                "mode_id": 4,
            }
            for role in p["assigned_roles"]
        }

    def transmit(self, n):
        assert n == 100

    def read(self):
        return {}

    def drain(self, c, append, alive):
        assert alive()
        return {}

    def close(self):
        pass


class Generator(Fake):
    def __init__(self, gate):
        self.tele = {}
        self.gate = gate
        self.sent = False

    def transmit(self, n):
        super().transmit(n)
        self.gate.set()

    def read(self):
        if not self.sent and self.gate.is_set():
            self.sent = True
            return {
                r: [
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
                        -37,
                        None,
                        b"\x01\x09" * 245,
                    ).wire()
                    for i in range(100)
                ]
                for r in self.p["assigned_roles"]
                if r != "tx"
            }
        return {}


def wait_for(c, url, states, timeout=16):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        v = checked(c.get(url))
        if v["state"] in states:
            return v
        if v["state"] in ("faulted", "failed", "interrupted"):
            raise RuntimeError(v)
        time.sleep(0.1)
    raise TimeoutError(v)


def cycle(c, task, retry=True):
    s = checked(
        c.post(
            "sessions",
            headers=headers(uid()),
            json={"task_id": task["task_id"], "task_version": 2},
        )
    )
    sid = s["session_id"]
    ready = wait_for(c, "sessions/" + sid, {"ready"})
    plan = task["plan_version_id"]
    first = checked(c.get("plans/" + plan + "/stations"))["items"][0]
    station = "stations/" + first["station_id"]
    prev = None
    results = []
    for decision in ["rejected", "accepted"] if retry else ["accepted"]:
        sv = checked(c.get(station))["version"]
        args = {
            "plan_version_id": plan,
            "session_id": sid,
            "generation": s["generation"],
            "reason": "设备验证 · 示例坐标",
            "previous_package_id": prev,
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [{"role": r["role"], "source": "planned"} for r in first["rx"]],
            },
            "capture": {"target_count": 100, "settle_ms": 3000},
        }
        run = checked(c.post(station + "/runs", headers=headers(uid(), sv), json=args))
        result = wait_for(c, "runs/" + run["run_id"], {"completed"}, timeout=35)
        for lane in result["items"]:
            live = checked(c.get(f"sessions/{sid}/live?role={lane['role']}"))
            assert live["run_id"] == run["run_id"]
            if ready["devices"][lane["role"]]["path"] == "cache":
                assert live["source"] == "cache" and not live["frames"]
            else:
                assert live["frames"]
            assert live["frame_epoch"] == result["frame_epoch"]
            assert not checked(
                c.get(f"sessions/{sid}/live?role={lane['role']}&after={live['after']}")
            )["frames"]
        prev = result["package_id"]
        path = "packages/" + prev
        preview = checked(
            c.post(
                path + "/preview",
                json={
                    "strategy": "auto",
                    "processing": {"align": True, "slope": True, "template": True},
                },
            )
        )
        assert preview["event"]["window_no"] and len(preview["links"]) == len(
            first["rx"]
        )
        for base in ["sessions/" + sid, path]:
            for mode in ("polar", "iq", "cir", "pdp"):
                resp = c.get(
                    base + "/wave?spatial=1&axis=packet&template=1&mode=" + mode
                )
                assert resp.status_code == 200 and b'"paired": ' in resp.content
        events = checked(c.get(path + "/events"))
        assert events["matched"] >= 100
        evidence = {}
        for lane in result["items"]:
            item = lane["item_id"]
            selected = checked(c.get(f"items/{item}/frames?scope=selected"))
            assert selected["total"] == 100
            evidence[item] = "100 个共同事件已回读"
            actual = [(f["wire"][0], f["wire"][1]) for f in selected["items"]]
            assert actual == [
                (e["seq"], e["tx_us"])
                for e in events["items"]
                if e["status"] == "selected"
            ]
        package = checked(c.get(path))
        checked(
            c.post(
                path + "/reviews",
                headers=headers(uid(), package["version"]),
                json={"decision": decision, "reason": "流程测试", "evidence": evidence},
            )
        )
        results.append(checked(c.get(path)))
    checked(
        c.post(
            "sessions/" + sid + "/stop",
            headers=headers(uid(), ready["version"]),
            json={"generation": s["generation"]},
        )
    )
    wait_for(c, "sessions/" + sid, {"closed"})
    return results


def test_cache_ready(monkeypatch):
    from csi_lab import coordinator

    commands = [
        {"stage": "listen", "answered_at": 1},
        {"stage": "transmit", "answered_at": 1000},
    ]
    monkeypatch.setattr(coordinator, "now", lambda: 2200)
    assert not coordinator.cache_ready(commands, 100, 10000)
    monkeypatch.setattr(coordinator, "now", lambda: 2240)
    assert coordinator.cache_ready(commands, 100, 10000)


def test_agent(hub):
    gate = threading.Event()
    _, plans = create_plans(hub)
    with ExitStack() as stack:
        for name, ids in [("PC-A", [0, 2]), ("MiniHost", [1])]:
            c = stack.enter_context(
                TestClient(
                    node_app(hub.app.state.store), base_url="https://localhost/node/v1/"
                )
            )
            code = checked(
                hub.post(
                    "access/invitations",
                    headers=headers(uid()),
                    json={"name": name, "kind": "node"},
                )
            )["code"]
            cred = checked(
                c.post("pair", json={"code": code, "name": name, "protocol": 1})
            )
            c.headers["Authorization"] = "Bearer " + cred["token"]

            def call(path, data, headers=None, method="POST", client=c):
                kw = {"content": data} if isinstance(data, bytes) else {"json": data}
                return checked(client.request(method, path, headers=headers, **kw))

            from test_control import info as board_info

            boards = [
                {
                    "firmware_id": i,
                    "info": board_info(i),
                    "hardware_id": str(i),
                    "port": "COM" + str(i),
                }
                for i in ids
            ]
            agent = Agent(call, cred["node_id"], boards, Generator(gate))
            thread = threading.Thread(target=agent.run)
            thread.start()
            stack.callback(thread.join, 4)
            stack.callback(agent.exit.set)
        for _ in range(50):
            if sum(x["online"] for x in checked(hub.get("nodes"))["items"]) == 2:
                break
            time.sleep(0.1)
        package = cycle(hub, plans[0], False)[0]
        assert package["status"] == "accepted"
        trace = checked(hub.get(f"runs/{package['run_id']}/trace"))
        assert (
            trace["recording_ns"]
            < trace["draining_ns"]
            <= trace["finalizing_ns"]
            < trace["committed_ns"]
        )
        assert trace["drain_ms"] == (trace["committed_ns"] - trace["draining_ns"]) / 1e6
        assert trace["matched"] == 100 and len(trace["agents"]) == 2
        for lane in trace["lanes"]:
            assert lane["record_count"] == 100
            assert lane["first_ns"] <= lane["end_ns"] < trace["committed_ns"]
        for node in trace["agents"]:
            a = node["transfer"]
            assert a["trace_id"] == trace["trace_id"]
            assert a["upload_peak"] and a["acks"] and a["upload_bytes"] > 0
