"""PC-A and MiniHost worker. The heartbeat, acquisition and uploads run independently."""

import argparse
import getpass
import hashlib
import http.client
import json
import os
import queue
import ssl
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .board import Driver, discover
from .frames import Frame, pack


class Rejected(RuntimeError):
    pass


class PairingRequired(Rejected):
    pass


class Endpoint:
    def __init__(self, url, ca, token=None):
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.path not in ("", "/")
            or u.query
            or u.fragment
        ):
            raise ValueError("需要节点 HTTPS 地址")
        self.host = u.hostname
        self.port = u.port or 443
        self.ctx = ssl.create_default_context(cafile=str(ca) if ca else None)
        self.local = threading.local()
        self.token = token

    def call(self, path, data, headers=None, method="POST"):
        h = dict(headers or {})
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
            h["Content-Type"] = "application/json"
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        for attempt in range(2):
            if not getattr(self.local, "connection", None):
                self.local.connection = http.client.HTTPSConnection(
                    self.host, self.port, timeout=1.8, context=self.ctx
                )
            c = self.local.connection
            try:
                c.request(method, "/node/v1/" + path, data, h)
                res = c.getresponse()
                raw = res.read()
                if path == "pair" and res.status == 403 and b"PAIRING_REQUIRED" in raw:
                    raise PairingRequired("需要节点配对码")
                if res.status >= 400:
                    raise Rejected(f"{path} {res.status} {raw[:180]!r}")
                return json.loads(raw)
            except (http.client.HTTPException, OSError):
                c.close()
                self.local.connection = None
                if attempt or path == "pair":
                    raise
        raise RuntimeError("request failed")


class Upload:
    def __init__(self, cmd, peer, call, executor):
        self.call = call
        self.executor = executor
        self.pending = []
        p = cmd["payload"]
        self.headers = {
            "X-Hub-Epoch": peer["hub_epoch"],
            "X-Node-Instance": peer["node_instance_id"],
            "X-Session-ID": cmd["session_id"],
            "X-Generation": str(cmd["generation"]),
            "X-Frame-Epoch": str(cmd["frame_epoch"]),
            "X-Package-ID": p["package_id"],
        }
        self.paths = {
            role: f"runs/{cmd['run_id']}/items/{key}/"
            for role, key in p["assigned_items"].items()
        }
        self.buffers = {role: [] for role in self.paths}
        self.count = {role: 0 for role in self.paths}
        self.chunks = {role: 0 for role in self.paths}
        self.last = {}
        self.flushed = time.monotonic()

    def send(self, role, no, data, index):
        headers = {
            **self.headers,
            "Content-Type": "application/octet-stream",
            "X-Content-SHA256": hashlib.sha256(data).hexdigest(),
        }
        ack = self.call(self.paths[role] + f"chunks/{no}", data, headers, "PUT")
        if ack["next_chunk_no"] != no + 1 or ack["next_source_index"] != index:
            raise Rejected("块确认位置不一致")

    def flush(self, role):
        if self.buffers[role]:
            if len(self.pending) >= 64:
                raise BufferError("原始上传积压")
            self.pending.append(
                self.executor.submit(
                    self.send,
                    role,
                    self.chunks[role],
                    pack(self.buffers[role]),
                    self.count[role],
                )
            )
            self.chunks[role] += 1
            self.buffers[role].clear()

    def append(self, data):
        while self.pending and self.pending[0].done():
            self.pending.pop(0).result()
        for r, rows in data.items():
            for row in rows:
                f = Frame.from_wire(self.count[r], row, time.monotonic_ns() // 1000)
                self.last[r] = f
                self.buffers[r].append(f)
                self.count[r] += 1
                if len(self.buffers[r]) >= 256:
                    self.flush(r)
        if time.monotonic() - self.flushed > 0.24:
            for r in self.paths:
                self.flush(r)
            self.flushed = time.monotonic()

    def end(self, summary, reason):
        for r in self.paths:
            self.flush(r)
        for task in self.pending:
            task.result()
        for r, path in self.paths.items():
            last = self.last.get(r)
            data = {
                "record_count": self.count[r],
                "chunk_count": self.chunks[r],
                "last_seq": last and last.seq,
                "last_tx_us": last and last.tx_us,
                "crc_errors": 0,
                "drops": last.drops if last else 0,
                "end_reason": reason,
                **summary.get(r, {}),
            }
            if not self.call(path + "end", data, self.headers, "PUT")["sealed"]:
                raise Rejected("末批未确认")


class Preview:
    """Latest frames only. Never queue display work behind a slow connection."""

    def __init__(self, agent, c):
        self.agent = agent
        self.info = {
            **agent.peer,
            **{k: c[k] for k in ("session_id", "generation", "frame_epoch", "run_id")},
        }
        self.count = {}
        self.buffers = {}
        self.next_send = 0

    def send(self, batches):
        for data in batches:
            with suppress(Rejected, OSError, http.client.HTTPException, ValueError):
                self.agent.call("live", data)

    def append(self, rows):
        for r, frames in rows.items():
            self.count[r] = self.count.get(r, 0) + len(frames)
            self.buffers.setdefault(r, deque(maxlen=96)).extend(frames)
        instant = time.monotonic()
        agent = self.agent
        if instant < self.next_send or (agent.showing and not agent.showing.done()):
            return
        batches = [
            {
                **self.info,
                "role": r,
                "first": self.count[r] - len(buf) + 1,
                "frames": list(buf),
            }
            for r, buf in self.buffers.items()
            if buf
        ]
        if batches:
            self.buffers.clear()
            self.next_send = instant + 0.08
            agent.showing = agent.display.submit(self.send, batches)


class Agent:
    def __init__(self, call, node_id, boards, driver=None):
        self.call = call
        self.peer = {"node_id": node_id, "node_instance_id": str(uuid.uuid4())}
        self.driver = driver or Driver(boards)
        self.boards = boards
        self.upload = None
        self.exit = threading.Event()
        self.commands = queue.Queue(maxsize=1)
        self.last = 0
        self.expires = 0
        self.session = None
        self.failure = None
        self.active_run = None
        self.allowed = None
        self.revoked = set()
        self.showing = None
        self.preview = None

    def heartbeat(self):
        offered = 0
        try:
            while not self.exit.is_set():
                start = time.monotonic()
                reply = self.call(
                    "exchange",
                    {
                        **self.peer,
                        "last_command_no": self.last,
                        "telemetry": self.driver.tele.copy(),
                    },
                )
                if reply["hub_epoch"] != self.peer["hub_epoch"]:
                    raise Rejected("Hub 已重启")
                self.expires = start + reply["lease_ms"] / 1000
                self.allowed = reply["session"] and reply["session"]["session_id"]
                for cmd in reply["commands"]:
                    no = cmd["command_no"]
                    if (
                        cmd.get("state") != "ack"
                        and cmd["type"] in ("void", "abort", "stop")
                        and cmd["run_id"]
                    ):
                        self.revoked.add(cmd["run_id"])
                    if no <= offered:
                        continue
                    if no != offered + 1:
                        raise Rejected("命令序号不连续")
                    self.commands.put_nowait((cmd, start + cmd["ttl_ms"] / 1000))
                    offered = no
                self.exit.wait(0.08 if self.allowed else 0.4)
        except Exception as exc:  # noqa: BLE001 - propagate worker failure to run()
            self.failure = exc
            self.exit.set()

    def alive(self):
        return (
            not self.exit.is_set()
            and time.monotonic() < self.expires
            and self.session == self.allowed
        )

    def close(self):
        self.preview = None
        self.driver.close()
        self.upload = None
        self.active_run = None
        self.session = None

    def process(self, c, deadline):
        if c["type"] == "void":
            return
        p = c["payload"]
        kind = c["type"]
        evidence = {"config_hash": p["config_hash"], "frame_epoch": p["frame_epoch"]}
        if kind == "configure":
            self.close()
            self.session = c["session_id"]
        if (
            c["session_id"] != self.session
            or not self.alive()
            or time.monotonic() >= deadline
        ):
            raise Rejected("会话或命令已过期")
        if kind in ("configure", "prepare"):
            self.upload = None
            self.active_run = c["run_id"]
            evidence["boards"] = self.driver.configure(
                p, observation=kind == "configure"
            )
            self.preview = Preview(self, c)
            evidence["state"] = "configured" if kind == "configure" else "prepared"
        elif kind == "trigger":
            if (
                not self.active_run
                or self.active_run != c["run_id"]
                or self.active_run in self.revoked
            ):
                raise Rejected("未准备或已取消")
            if c["stage"] == "listen":
                self.upload = Upload(c, self.peer, self.call, self.executor)
                evidence["state"] = (
                    "bridge_pending" if self.driver.bridge is not None else "listening"
                )
            elif c["stage"] == "transmit":
                self.driver.transmit(p["target_count"])
                evidence["state"] = "started"
            else:
                raise Rejected("未知启动阶段")
        elif kind in ("drain", "abort"):
            if self.active_run != c["run_id"]:
                raise Rejected("录制代次不符")
            if not self.upload:
                self.upload = Upload(c, self.peer, self.call, self.executor)
            summary = self.driver.drain(c, self.upload.append, self.alive)
            self.upload.end(summary, "complete" if kind == "drain" else "cancelled")
            self.preview = None
            self.upload = None
            self.active_run = None
            self.driver.close()
            evidence["state"] = "drained" if kind == "drain" else "aborted"
        elif kind == "stop":
            self.close()
            evidence["state"] = "stopped"
        else:
            raise Rejected("未知命令")
        return evidence

    def perform(self, c, deadline):
        if c["command_no"] != self.last + 1:
            raise Rejected("命令乱序")
        data = {**self.peer, "command_no": c["command_no"], "ok": True}
        try:
            data["evidence"] = self.process(c, deadline)
        except Exception as exc:  # noqa: BLE001 - driver errors must stop radios and fail the command
            self.close()
            data.update(ok=False, error=str(exc)[:300])
        if c["type"] != "void":
            self.call("commands/" + c["command_id"] + "/ack", data, method="PUT")
        self.last = c["command_no"]

    def run(self):
        info = self.call(
            "hello",
            {**self.peer, "driver": __version__, "protocol": 1, "devices": self.boards},
        )
        self.peer["hub_epoch"] = info["hub_epoch"]
        beat = threading.Thread(target=self.heartbeat, name="heartbeat")
        with (
            ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="preview"
            ) as self.display,
            ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="upload"
            ) as self.executor,
        ):
            beat.start()
            try:
                while not self.exit.is_set():
                    if self.session and not self.alive():
                        self.close()
                    try:
                        c, deadline = self.commands.get(
                            timeout=0.003 if self.session else 0.12
                        )
                    except queue.Empty:
                        if self.session:
                            rows = self.driver.read()
                            if self.upload:
                                self.upload.append(rows)
                            if self.preview:
                                self.preview.append(rows)
                    else:
                        self.perform(c, deadline)
            finally:
                self.exit.set()
                self.close()
                beat.join()
        if self.failure:
            raise self.failure


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--ca")
    parser.add_argument("--ids", nargs="+", type=int, required=True, choices=range(3))
    parser.add_argument("--air", type=int, choices=range(3))
    parser.add_argument("--ethernet", action="store_true")
    parser.add_argument("--cache", nargs="+", type=int, default=[], choices=range(2))
    parser.add_argument(
        "--credentials", type=Path, default=Path("node-credentials.json")
    )
    args = parser.parse_args()
    boards = discover(args.ids, args.ethernet, args.cache, args.air)
    api = Endpoint(args.url, args.ca)
    file = args.credentials
    if file.exists():
        cred = json.loads(file.read_text(encoding="utf-8"))
        if cred["url"] != args.url or cred["name"] != args.name:
            raise ValueError("请为不同 Hub 或节点指定独立凭据文件")
    else:
        params = {"name": args.name, "protocol": 1}
        try:
            cred = api.call("pair", params)
        except PairingRequired:
            cred = api.call(
                "pair", {**params, "code": getpass.getpass("Node pairing code: ")}
            )
        cred.update(url=args.url, name=args.name)
        with os.fdopen(
            os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf-8",
        ) as out:
            json.dump(cred, out)
    api.token = cred["token"]
    print(args.name, "ready", flush=True)
    Agent(api.call, cred["node_id"], boards).run()


if __name__ == "__main__":
    main()
