"""S31 direct copper link and ESP-NOW buffered readout."""

import base64
import re
import secrets
import socket
import struct
import time
import zlib
from pathlib import Path

from .protocol import HEAD

ETH = "169.254.195.90"
LOCAL = "169.254.195.89"
KEY = Path(__file__).resolve().parents[2] / "main" / "ether_key.h"


class Ethernet:
    def __init__(self, key_file=KEY):
        match = re.search(rb'"([0-9a-f]{32})"', key_file.read_bytes())
        if not match:
            raise ValueError("无效的 S31 网口配置")
        self.key = match[1]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((LOCAL, 0))
        self.sock.connect((ETH, 48781))

    def exchange(self, cmd):
        nonce = secrets.token_hex(4).encode()
        self.sock.settimeout(0.35)
        self.sock.send(self.key + b" " + nonce + b" " + cmd.encode())
        until = time.monotonic() + 1
        while time.monotonic() < until:
            data = self.sock.recv(1400)
            if data.startswith(nonce):
                return data[8:]
        raise TimeoutError("S31 网口无响应")

    def close(self):
        self.sock.close()


def wire_row(row):
    return [*row[:8], base64.b64encode(row[8]).decode(), *row[9:]]


def unpack_frame(data, gen):
    if len(data) < HEAD.size + 5 or zlib.crc32(data[:-4]) != int.from_bytes(
        data[-4:], "little"
    ):
        raise ValueError("缓存帧 CRC 错误")
    magic, epoch, seq, ts, drop, n, fmt, ch, sec, bad, rssi = HEAD.unpack_from(data)
    if magic != b"C5IQ" or gen != epoch or len(data) != HEAD.size + 5 + n:
        raise ValueError("缓存帧会话或长度不符")
    noise = struct.unpack_from("b", data, HEAD.size)[0]
    return wire_row(
        (seq, ts, fmt, n, ch, sec, rssi, bad, data[HEAD.size + 1 : -4], drop, noise)
    )


class Burst:
    def __init__(self, c, command, port):
        self.port = port
        self.command = command
        self.cfg = c
        self.remote = c["cache"]
        self.status = {}
        self.phase = "准备"
        self.active = None
        self.next_poll = 0
        self.index = 0
        self.consumed = False

    def send(self, line):
        return self.command(self.cfg["src"], line)

    def arm(self):
        for i in self.remote:
            self.send(
                f"ARM {i} " + "{ch} {mode} {force} {period} {gen}".format(**self.cfg)
            )

    def inspect(self, i, alive=lambda: True):
        from csi_lab.readout import query_cache

        status = query_cache(self.port, i, self.cfg["gen"], alive)
        previous = self.status.get(str(i))
        if previous and previous["capacity"] != status["capacity"]:
            raise RuntimeError(f"无线接收板 {i} 缓存容量发生变化，请重新连接")
        self.status[str(i)] = status
        return status

    def close(self):
        self.send("STOP")
        for i in self.remote:
            self.send(f"FREE {i} {self.cfg['gen']}")

    def advance(self, arm, n, rows):
        now = time.monotonic()
        if not arm:
            if self.active:
                self.send("STOP")
                self.active = None
                self.phase = "就绪"
            if now >= self.next_poll:
                for i in self.remote:
                    self.inspect(i)
                self.next_poll = now + 4
                self.phase = "就绪"
            return
        if self.active != arm:
            if self.consumed:
                raise ValueError("本轮缓存已封存，请重新连接后再采集")
            self.active = arm
            self.phase = "准备"
            self.start = now + 0.35
            self.index = 0
        if self.phase == "准备" and now >= self.start:
            for i in self.remote:
                if self.inspect(i)["count"]:
                    raise ValueError("本轮缓存非空，请重新连接")
            self.consumed = True
            count = min(
                n + max(8, n // 5), min(v["capacity"] for v in self.status.values())
            )
            if count < n:
                raise ValueError("可用缓存不足")
            self.end = time.monotonic() + count * self.cfg["period"] / 1e6 + 0.04
            self.phase = "采集中"
            self.next_poll = 0
        if self.phase == "采集中":
            now = time.monotonic()
            if now >= self.end:
                self.send("STOP")
                time.sleep(0.06)
                for i in self.remote:
                    self.inspect(i)
                from csi_lab.readout import Reader, transfer_stats

                reader = Reader(
                    self.port, self.cfg["gen"], transfer_stats(), lambda: True
                )
                self.stream = reader.stream(
                    {str(i): (i, self.status[str(i)]["count"]) for i in self.remote},
                    {r: v["capacity"] for r, v in self.status.items()},
                )
                self.received = dict.fromkeys(self.status, 0)
                self.phase = "回传中"
            elif now >= self.next_poll:
                self.send("RUN " + str(min(2500, max(1, int((self.end - now) * 1000)))))
                self.next_poll = now + 1
        if self.phase == "回传中":
            for _ in range(16):
                result = next(self.stream, None)
                if result is None:
                    self.phase = "已回传"
                    break
                r, row = result
                rows.setdefault(r, []).append(row)
                self.received[r] += 1
                self.index = max(self.received.values())
