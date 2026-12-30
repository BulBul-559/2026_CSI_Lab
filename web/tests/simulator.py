"""Run only inside the temporary Playwright Hub. No device access."""

import secrets
import threading
import zlib
from contextlib import contextmanager

from fastapi.testclient import TestClient

from csi_lab.agent import Agent
from csi_lab.capacity import CACHE_TARGET, cache_slots
from csi_lab.frames import Frame
from csi_lab.nodes import node_app
from csi_lab.store import digest, now, uid


class SimulatedIQ:
    """A single wired S31 in the disposable Playwright Hub."""

    def __init__(self, service):
        self.service = service
        self.boot = secrets.token_hex(8)
        with service.store.transaction(True) as cx:
            cx.execute(
                "UPDATE device SET physical_id='f00000000002' WHERE firmware_id=2"
            )

    def choices(self):
        return [("f00000000002", "s31-iq8-20m-179456", 2462000000)]

    def preflight(self, device, profile, hz):
        return dict(
            physical_id=device["physical_id"],
            board=device["model"],
            profile=profile["id"],
            boot_id=self.boot,
            application="csi",
            sample_count=profile["sample_count"],
            sample_rate_hz=profile["sample_rate_hz"],
            center_hz=hz,
            order="IQ",
            order_verified=False,
            silence_verified=False,
            iq_elf="b" * 64,
        )

    def batch(self, pre, stop, rounds):
        for n in range(1, rounds + 1):
            if stop.wait(0.08) or not self.service.authorized():
                return
            raw = bytes((n, 7)) * pre["sample_count"]
            meta = dict(
                pre,
                application="iq",
                boot_id="2" * 16,
                round=n,
                receipt=f"DATA 179456 {zlib.crc32(raw):08x} 42 1 8973 179456",
            )
            yield raw, meta
        self.boot = secrets.token_hex(8)
        meta.update(recovery="confirmed", restored_boot_id=self.boot)


class Boards:
    bridge = None

    def __init__(self):
        self.tele = {}
        self.rows = []

    def set_inventory(self, boards):
        self.inventory = boards

    def trial_transmit(self, target):
        self.rows = self.packet[:target]

    def release_trial(self, p):
        self.close()

    def configure(self, p, observation):
        self.close()
        cfg = p["config"]
        self.receivers = {r["role"]: r["path"] for r in cfg["rx"]}
        self.packet = [
            Frame(
                i,
                i,
                i * 10000,
                0,
                None,
                cfg["fmt"],
                cfg["channel"],
                cfg["secondary"],
                0,
                -43,
                -96,
                b"\x05\x14" * (cfg["length"] // 2),
            ).wire()
            for i in range(100)
        ]
        if observation and "B" not in p["devices"]:
            self.rows = self.packet
        return {
            r: {
                **p["devices"][r],
                "channel": cfg["channel"],
                "mode_id": cfg["mode_id"],
                "count": 0,
            }
            for r in p["assigned_roles"]
        }

    def transmit(self, target):
        self.rows = self.packet

    def read(self):
        batch, self.rows = self.rows, []
        return (
            {role: batch for role, path in self.receivers.items() if path == "usb"}
            if batch
            else {}
        )

    def drain(self, c, append, alive):
        append(self.read())
        if c["type"] == "trial_drain":
            append({"B": self.packet[:20]})
            return {"A": {"crc_errors": 0}, "B": {"cache_count": 20}}
        cached = [role for role, path in self.receivers.items() if path == "cache"]
        append({role: self.packet for role in cached})
        return {role: {"cache_count": len(self.packet)} for role in cached}

    def close(self):
        self.rows = []


@contextmanager
def simulate(store, *, wired=False):
    token = secrets.token_urlsafe()
    node = uid()
    with store.transaction(True) as cx:
        cx.execute(
            "INSERT INTO node(node_id,name,token_hash,created_at) VALUES(?,?,?,?)",
            (node, "模拟节点", digest(token), now()),
        )
    with TestClient(node_app(store), base_url="https://localhost/node/v1/") as c:
        c.headers["Authorization"] = "Bearer " + token

        def call(path, data, headers=None, method="POST"):
            kw = {"content": data} if isinstance(data, bytes) else {"json": data}
            result = c.request(method, path, headers=headers, **kw)
            result.raise_for_status()
            return result.json()

        boards = [
            {
                "firmware_id": i,
                "port": f"SIM{i}",
                "hardware_id": f"board-{i}",
                "path": "cache" if i == 1 and not wired else "usb",
                "cache_capacity": cache_slots(CACHE_TARGET)
                if i == 1 and not wired
                else None,
            }
            for i in range(3)
        ]

        def describe(scan):
            for b in scan["devices"]:
                fid = b["firmware_id"]
                b["info"] = {
                    "physical_id": f"f0000000000{fid}",
                    "firmware": "0.5.0",
                    "boot_id": "simulation",
                    "build_id": "mock",
                    "built_at": None,
                    "uptime_ms": 12345,
                    "reset_reason": 1,
                    "psram_bytes": 8388608,
                    "slots": b["cache_capacity"],
                    "protocols": [3],
                    "bands": ["2.4", "5"],
                    "modes": list(range(18)),
                    "paths": [b["path"]],
                    "idle": True,
                }

        node = Agent(
            call,
            node,
            boards,
            Boards(),
            scanner=lambda: {"devices": [b.copy() for b in boards]},
            describe=describe,
        )
        thread = threading.Thread(target=node.run)
        thread.start()
        try:
            yield
        finally:
            node.exit.set()
            thread.join(6)
            assert not thread.is_alive() and not node.failure
