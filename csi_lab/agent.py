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
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .board import SERIALS, Driver, PartialReadError, scan_links
from .board_info import enrich, unavailable_csi
from .capacity import RANGE_PROTOCOL
from .discovery import RoutedHTTPS, Routes
from .frames import Frame, pack
from .hardware.port_guard import PortGuard
from .trial import Trial


class Rejected(RuntimeError):
    pass


class CommandExpired(Rejected):
    """The Hub has explicitly rejected an expired or revoked command."""


def reject_response(path, status, raw):
    if path == "pair" and status == 403 and b"PAIRING_REQUIRED" in raw:
        raise PairingRequired("需要节点配对码")
    message = f"{path} {status} {raw[:180]!r}"
    if status == 409:
        with suppress(ValueError, KeyError, TypeError):
            if json.loads(raw)["error"]["code"] == "EXPIRED":
                raise CommandExpired(message)
    raise Rejected(message)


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
        self.routes = None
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
                self.local.connection = (
                    RoutedHTTPS(
                        self.host,
                        self.port,
                        self.ctx,
                        self.routes.route,
                        self.routes.pin,
                    )
                    if self.routes
                    else http.client.HTTPSConnection(
                        self.host, self.port, timeout=1.8, context=self.ctx
                    )
                )
            c = self.local.connection
            try:
                c.request(method, "/node/v1/" + path, data, h)
                res = c.getresponse()
                raw = res.read()
                if res.status >= 400:
                    reject_response(path, res.status, raw)
                body = json.loads(raw)
                if path == "hello" and self.routes and body.get("hub_hostname"):
                    self.routes.remember(body["hub_hostname"])
                return body
            except (http.client.HTTPException, OSError):
                c.close()
                self.local.connection = None
                if attempt or path == "pair":
                    raise
        raise RuntimeError("request failed")


class Upload:
    def __init__(self, cmd, peer, call, executor, alive=lambda: True):
        self.call = call
        self.executor = executor
        self.alive = alive
        self.closed = threading.Event()
        self.sealed = set()
        self.finishing = False
        self.backlogged = False
        self.pending = []
        self.metrics = {
            "upload_peak": 0,
            "coalesced": 0,
            "upload_bytes": 0,
            "ack_ns": 0,
            "ack_max_ns": 0,
            "acks": 0,
        }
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

    def close(self):
        self.closed.set()
        for task in self.pending:
            task.cancel()

    def check(self, active=None):
        if self.closed.is_set() or not self.alive() or (active and not active()):
            raise TimeoutError("上传已超过命令期限或会话已失效")

    def send(self, role, no, data, index):
        self.check()
        begin = time.monotonic_ns()
        headers = {
            **self.headers,
            "Content-Type": "application/octet-stream",
            "X-Content-SHA256": hashlib.sha256(data).hexdigest(),
        }
        ack = self.call(self.paths[role] + f"chunks/{no}", data, headers, "PUT")
        if ack["next_chunk_no"] != no + 1 or ack["next_source_index"] != index:
            raise Rejected("块确认位置不一致")
        return len(data), time.monotonic_ns() - begin

    def collect(self, task):
        size, elapsed = task.result()
        self.metrics["upload_bytes"] += size
        self.metrics["ack_ns"] += elapsed
        self.metrics["acks"] += 1
        self.metrics["ack_max_ns"] = max(self.metrics["ack_max_ns"], elapsed)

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
            self.metrics["upload_peak"] = max(
                self.metrics["upload_peak"], len(self.pending)
            )
            self.buffers[role].clear()

    def append(self, data):
        if self.finishing:
            return
        while self.pending and self.pending[0].done():
            self.collect(self.pending.pop(0))
        for r, rows in data.items():
            for row in rows:
                f = Frame.from_wire(self.count[r], row, time.monotonic_ns() // 1000)
                self.last[r] = f
                self.buffers[r].append(f)
                self.count[r] += 1
                if len(self.buffers[r]) >= 256:
                    self.flush(r)
        now = time.monotonic()
        if now - self.flushed > 0.24:
            # The writer is serial. Until it catches up, keep reading into the
            # next CSB1 block instead of queuing a small PUT every 240 ms.
            # Full blocks above and the final flush in end() are unconditional.
            if self.pending:
                if not self.backlogged:
                    self.metrics["coalesced"] += 1
                self.backlogged = True
                return
            self.backlogged = False
            for r in self.paths:
                self.flush(r)
            self.flushed = now

    def end(self, summary, reason, active=None):
        self.finishing = True
        self.check(active)
        begin = time.monotonic_ns()
        for r in self.paths:
            self.flush(r)
        # The heartbeat can revoke this drain while a slow disk or a lost
        # response is delaying a chunk. Leave the prefix for the abort command.
        while self.pending:
            self.check(active)
            task = self.pending[0]
            if task.done():
                self.collect(task)
                self.pending.pop(0)
            else:
                wait([task], timeout=0.04)
        self.metrics["upload_wait_ns"] = time.monotonic_ns() - begin
        for r, path in self.paths.items():
            if r in self.sealed:
                continue
            self.check(active)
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
            self.sealed.add(r)
        self.check(active)
        self.metrics["finish_ns"] = time.monotonic_ns() - begin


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
        # Under sustained upload pressure send only a recent preview sample.
        # Keep the real cursor so the Hub can expose a display gap. This
        # buffer is independent of the complete raw recording.
        busy = agent.upload is not None and agent.upload.backlogged
        batches = []
        for role, buf in self.buffers.items():
            if not buf:
                continue
            frames = list(buf)[-8:] if busy else list(buf)
            batches.append(
                {
                    **self.info,
                    "role": role,
                    "first": self.count[role] - len(frames) + 1,
                    "frames": frames,
                }
            )
        if batches:
            self.buffers.clear()
            self.next_send = instant + (0.32 if busy else 0.08)
            agent.showing = agent.display.submit(self.send, batches)


class Agent:
    def __init__(
        self,
        call,
        node_id,
        boards,
        driver=None,
        scanner=None,
        probe=None,
        describe=enrich,
        scan_ids=None,
    ):
        self.call = call
        self.peer = {"node_id": node_id, "node_instance_id": str(uuid.uuid4())}
        self.driver = driver or Driver(boards)
        self.boards = boards
        self.scanner = scanner
        self.probe = probe
        self.describe = describe
        self.scan_ids = set(SERIALS.values() if scan_ids is None else scan_ids)
        self.scan_guard = None
        self.excluded = set()
        self.refresh_id = None
        self.scan = None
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
        self.drained_run = None
        self.read_failure = None
        self.trial = None
        self.showing = None
        self.preview = None

    def _blocked(self, purpose):
        policy = self.call("scan-gate", {**self.peer, "purpose": purpose})
        if policy.get("pause", True):
            return None
        checks = [
            c for c in policy["checks"] if SERIALS.get(c["serial"]) in self.scan_ids
        ]
        blocked = unavailable_csi(checks) if checks else set()
        if blocked and blocked != self.excluded:
            print(
                f"CSI 已跳过板卡 {sorted(blocked)}。如需恢复，请在本机管理页核验有线连接并切回 CSI。",
                flush=True,
            )
        self.excluded = blocked
        return blocked

    def _idle_scan(self, info):
        guard = self.scan_guard
        if guard and not guard.acquire(timeout=0):
            return
        try:
            request_id = self.refresh_id
            blocked = self._blocked("idle") if guard else set()
            if blocked is None or self.allowed or self.exit.is_set():
                return
            latest = self.scanner(blocked) if blocked else self.scanner()
            if blocked:
                latest["devices"] = [
                    b for b in latest["devices"] if b["firmware_id"] not in blocked
                ]
            if self.probe and info.get("accept_presence") and not self.allowed:
                latest["presence"] = self.probe(latest["devices"], bool(request_id))
                latest["refresh_id"] = request_id
            if info.get("board_info") == 1 and not self.allowed:
                self.describe(latest)
                latest["trial_protocol"] = 1
                if info.get("queue_protocol") == 1:
                    latest["queue_protocol"] = 1
            if not self.allowed:
                self.driver.set_inventory(latest["devices"])
                self.scan = latest
        finally:
            if guard:
                guard.release()

    def heartbeat(self):
        offered = 0
        reported = None
        try:
            while not self.exit.is_set():
                start = time.monotonic()
                scan = self.scan
                reply = self.call(
                    "exchange",
                    {
                        **self.peer,
                        "last_command_no": self.last,
                        "telemetry": self.driver.tele.copy(),
                        **({"scan": scan} if scan is not reported else {}),
                    },
                )
                if reply["hub_epoch"] != self.peer["hub_epoch"]:
                    raise Rejected("Hub 已重启")
                reported = scan
                self.refresh_id = reply.get("refresh_id")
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
        self.trial = None
        if self.upload:
            self.upload.close()
        self.driver.close()
        self.upload = None
        self.active_run = None
        self.session = None

    def read_session(self):
        try:
            return self.driver.read()
        except (OSError, ValueError, RuntimeError) as exc:
            if not self.upload or not self.upload.paths or not self.alive():
                raise
            # A broken port cannot process the next trigger or drain. Stop local
            # radios before waiting for the final short block to reach the Hub.
            self.read_failure = self.active_run
            self.driver.close()
            deadline = time.monotonic() + 4
            try:
                if isinstance(exc, PartialReadError):
                    self.upload.append(exc.rows)
                self.upload.end(
                    {}, "receiver_failed", lambda: time.monotonic() < deadline
                )
            finally:
                self.close()
            return {}

    def process(self, c, deadline):
        if c["type"] == "void":
            return
        p = c["payload"]
        kind = c["type"]
        evidence = {"config_hash": p["config_hash"], "frame_epoch": p["frame_epoch"]}
        if kind in ("configure", "trial_prepare"):
            self.close()
            if self.scan_guard:
                with self.scan_guard:
                    blocked = self._blocked("configure")
                    if blocked is None or any(
                        p["devices"][r]["firmware_id"] in blocked
                        for r in p["assigned_roles"]
                    ):
                        raise Rejected(
                            "IQ 设备尚未释放或未核实，请在本机管理页核验并切回 CSI"
                        )
            self.session = c["session_id"]
        if (
            c["session_id"] != self.session
            or not self.alive()
            or time.monotonic() >= deadline
        ):
            raise Rejected("会话或命令已过期")
        if kind == "trial_prepare":
            self.trial = Trial(p)
            evidence["boards"] = self.driver.configure(p, observation=False)
            evidence["state"] = "prepared"
        elif kind.startswith("trial_"):
            trial = self.trial
            if not trial or trial.identity != (
                p["generation"],
                p["frame_epoch"],
                p["config_hash"],
            ):
                raise Rejected("试发代次已变，需重新核对空闲状态")
            if kind == "trial_tx":
                self.driver.trial_transmit(p["target_count"])
                evidence["state"] = "started"
            elif kind == "trial_drain":

                def active_trial():
                    return self.alive() and time.monotonic() < deadline

                summary = self.driver.drain(c, trial.append, active_trial)
                if not active_trial():
                    raise Rejected("试发回读超时")
                evidence.update(state="drained", lanes=trial.report(summary))
            elif kind == "trial_stop":
                self.driver.release_trial(p)
                self.close()
                evidence["state"] = "stopped"
            else:
                raise Rejected("未知自检命令")
        elif kind in ("configure", "prepare"):
            self.upload = None
            self.active_run = c["run_id"]
            evidence["boards"] = self.driver.configure(
                p, observation=kind == "configure" and not p.get("queue_line_id")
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
                self.upload = Upload(c, self.peer, self.call, self.executor, self.alive)
                evidence["state"] = (
                    "bridge_pending" if self.driver.bridge is not None else "listening"
                )
            elif c["stage"] == "transmit":
                self.driver.transmit(p["target_count"])
                evidence["state"] = "started"
            else:
                raise Rejected("未知启动阶段")
        elif kind in ("drain", "abort"):
            if kind == "abort" and c["run_id"] and c["run_id"] == self.drained_run:
                # A faster peer may have already sealed its wired lane while
                # the other node was still reading the receiver cache.
                evidence["state"] = "aborted"
                return evidence
            if self.active_run != c["run_id"]:
                raise Rejected("录制代次不符")
            if not self.upload:
                self.upload = Upload(c, self.peer, self.call, self.executor, self.alive)

            def active():
                if kind == "drain" and c["run_id"] in self.revoked:
                    raise InterruptedError("回传已取消")
                return self.alive() and time.monotonic() < deadline

            begin, cpu = time.monotonic_ns(), time.process_time_ns()
            if isinstance(self.driver, Driver):

                def pressure():
                    # Do not queue another range behind a stalled disk. This
                    # thread can wait without blocking heartbeat or revoke.
                    while len(self.upload.pending) >= 32:
                        if not active():
                            raise TimeoutError("原始数据上传超时")
                        if self.upload.pending[0].done():
                            self.upload.collect(self.upload.pending.pop(0))
                        else:
                            time.sleep(0.01)
                    return len(self.upload.pending) >= 8

                self.driver.pressure = pressure
            try:
                try:
                    summary = self.driver.drain(c, self.upload.append, active)
                except InterruptedError:
                    raise
                except (RuntimeError, OSError, ValueError) as exc:
                    if active():
                        # Retain even the last short contiguous prefix. A failing
                        # end reason prevents publication as a complete capture.
                        totals = getattr(self.driver, "transfer", {}).get("lanes", {})
                        self.driver.close()
                        if isinstance(exc, PartialReadError):
                            self.upload.append(exc.rows)
                        self.upload.end(
                            {r: {"cache_count": v["total"]} for r, v in totals.items()},
                            "readout_failed" if kind == "drain" else "cancelled",
                            active,
                        )
                    raise
                self.upload.end(
                    summary, "complete" if kind == "drain" else "cancelled", active
                )
            except InterruptedError:
                if kind != "drain" or c["run_id"] not in self.revoked:
                    raise
                # Abort can resume the same upload and seal any remaining lanes.
                return
            finally:
                if isinstance(self.driver, Driver):
                    self.driver.pressure = lambda: False
            if p.get("trace_id"):
                evidence["transfer"] = {
                    "trace_id": p.get("trace_id"),
                    "driver": getattr(self.driver, "transfer", {}),
                    **self.upload.metrics,
                    "duration_ns": time.monotonic_ns() - begin,
                    "process_cpu_ns": time.process_time_ns() - cpu,
                }
            self.drained_run = c["run_id"]
            self.preview = None
            self.upload = None
            self.active_run = None
            if p.get("queue_line_id"):
                self.driver.release_trial(p)
            else:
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
        if (
            self.read_failure
            and c["run_id"] == self.read_failure
            and c["type"] in ("trigger", "drain")
        ):
            # The failed end marker revokes outstanding trigger/drain commands.
            # Acknowledge only the ensuing abort, without claiming cleanup.
            self.last = c["command_no"]
            return
        data = {**self.peer, "command_no": c["command_no"], "ok": True}
        try:
            if (
                self.read_failure
                and c["run_id"] == self.read_failure
                and c["type"] == "abort"
            ):
                raise Rejected("接收节点读取失败，请检查供电和接线后重新核验")
            data["evidence"] = self.process(c, deadline)
        except Exception as exc:  # noqa: BLE001 - driver errors must stop radios and fail the command
            if (
                c["type"] == "drain"
                and c["payload"].get("trace_id")
                and isinstance(self.driver, Driver)
            ):
                data["evidence"] = {
                    "transfer": {
                        "trace_id": c["payload"]["trace_id"],
                        "driver": getattr(self.driver, "transfer", {}),
                    }
                }
            self.close()
            data.update(ok=False, error=str(exc)[:300])
        if c["type"] != "void" and not (
            c["type"] == "drain" and c["run_id"] in self.revoked
        ):
            try:
                self.call("commands/" + c["command_id"] + "/ack", data, method="PUT")
            except CommandExpired:
                # A peer can fail after our drain completes but before its ACK.
                # The next heartbeat would mark this same run revoked. Advance
                # the cursor once so the explicit abort/stop can still arrive.
                if c["type"] != "drain" or not c["run_id"]:
                    raise
                self.revoked.add(c["run_id"])
        self.last = c["command_no"]

    def run(self):
        try:
            info = self.call(
                "hello",
                {
                    **self.peer,
                    "driver": __version__,
                    "protocol": 1,
                    "readout_protocol": RANGE_PROTOCOL,
                    "devices": self.boards,
                },
            )
        except Rejected as exc:
            if str(exc).startswith("hello 422"):
                raise Rejected(
                    "Hub 拒绝节点登记，请核对接线配置并升级 Hub 至支持 RANGE v3 的版本"
                ) from exc
            raise
        if info.get("readout_protocol") != RANGE_PROTOCOL:
            raise Rejected("Hub 未确认 RANGE v3，请升级 Hub 并重启")
        self.peer["hub_epoch"] = info["hub_epoch"]
        if info.get("scan_guard") == 1:
            self.scan_guard = PortGuard(info["hub_epoch"])
        next_scan = 0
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
                            rows = self.read_session()
                            if self.trial:
                                self.trial.append(rows)
                            if self.upload:
                                self.upload.append(rows)
                            if self.preview:
                                self.preview.append(rows)
                        elif (
                            self.scanner
                            and (info.get("accept_scan") or self.scan_guard)
                            and not self.allowed
                            and (
                                time.monotonic() >= next_scan
                                or (
                                    self.refresh_id
                                    and self.refresh_id
                                    != (self.scan or {}).get("refresh_id")
                                )
                            )
                        ):
                            self._idle_scan(info)
                            next_scan = time.monotonic() + 2
                    else:
                        self.perform(c, deadline)
            finally:
                self.exit.set()
                self.close()
                beat.join()
        if self.failure:
            raise self.failure


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--route", choices=["local", "discover"])
    parser.add_argument("--name", required=True)
    parser.add_argument("--ca")
    known = sorted(set(SERIALS.values()))
    boards = parser.add_mutually_exclusive_group(required=True)
    boards.add_argument("--ids", nargs="+", type=int, choices=known)
    boards.add_argument(
        "--all-boards",
        dest="ids",
        action="store_const",
        const=known,
        help="空闲时自动识别此版本登记的全部板卡，支持空机启动和换线",
    )
    parser.add_argument("--air", type=int, choices=known)
    parser.add_argument("--ethernet", action="store_true")
    parser.add_argument(
        "--auto-paths",
        action="store_true",
        help="优先检测有线板卡，允许缺席的发射板经本机 USB C5 无线控制、接收板经有线发射板回传",
    )
    parser.add_argument("--cache", nargs="+", type=int, default=[], choices=range(2))
    parser.add_argument(
        "--credentials", type=Path, default=Path("node-credentials.json")
    )
    return parser.parse_args(argv)


def _scan_links(args, excluded=()):
    if excluded:
        args = argparse.Namespace(
            **{**vars(args), "ids": [i for i in args.ids if i not in excluded]}
        )
    return scan_links(args)


def main():
    from .presence import poll

    args = parse_args()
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
    if args.route:
        api.routes = Routes(
            file.parent, args.ca, api.host, api.port, args.route == "local"
        )
    api.token = cred["token"]
    print(args.name, "ready", flush=True)
    while True:
        try:
            if api.routes:
                api.local = threading.local()
                api.routes.select(api.ctx)
            # Even Ethernet detection sends INFO. Wait for Hub policy before
            # the first active probe, including after an Agent reconnect.
            Agent(
                api.call,
                cred["node_id"],
                [],
                scanner=lambda excluded=(): _scan_links(args, excluded),
                scan_ids=args.ids,
                probe=poll,
            ).run()
            return
        except Rejected as exc:
            if "STALE_INSTANCE" not in str(exc) and "NODE_BUSY" not in str(exc):
                raise
        except (OSError, http.client.HTTPException):
            pass
        print("Hub 失联或租期过期，等待原会话释放后重新登记。", flush=True)
        time.sleep(7)


if __name__ == "__main__":
    main()
