"""Bounded cache reads. The receiver index is local to a lane, never a pair ID."""

import secrets
import struct
import time
import zlib
from dataclasses import dataclass

from transport import unpack_frame

HEADER = struct.Struct("<4sBBBBIIHHHHH")
CHECK = struct.Struct("<I")
QUERY = 65535
MAX_WIRE = 600
PROTOCOL = {1: "PULL", 2: "BIN", 3: "RANGE"}


def negotiate(bridge, receivers, limit=3):
    """Choose a path before requesting data. V2 wraps a legacy cache response."""
    versions = (bridge or {}).get("protocols", [])
    if 2 not in versions or limit == 1:
        return 1
    peers = [(rx or {}).get("protocols", []) for rx in receivers]
    if not peers or any(1 not in p for p in peers):
        return 1
    if limit == 3 and 3 in versions and all(3 in p for p in peers):
        return 3
    return 2


def uncobs(data):
    out = bytearray()
    at = 0
    while at < len(data):
        size = data[at]
        if not size or at + size > len(data):
            raise ValueError("串口帧边界错误")
        out.extend(data[at + 1 : at + size])
        at += size
        if size != 255 and at < len(data):
            out.append(0)
    return bytes(out)


def exchange(port, request, until, alive):
    """Connected UDP checks its peer. Both transports can skip unrelated bytes."""
    cmd = request.encode("ascii")
    if hasattr(port, "sock"):
        nonce = secrets.token_hex(4).encode()
        port.sock.send(port.key + b" " + nonce + b" " + cmd)
        while alive() and (remaining := until - time.monotonic()) > 0:
            port.sock.settimeout(min(0.04, remaining))
            try:
                data = port.sock.recv(1400)
            except TimeoutError:
                continue
            if data.startswith(nonce) and len(data) <= 8 + MAX_WIRE:
                yield data[8:]
    else:
        port.write(b"\n" + cmd + b"\n")
        buf = bytearray()
        while alive() and time.monotonic() < until:
            buf.extend(port.read(min(port.in_waiting or 1, 4096)))
            while (n := buf.find(0)) >= 0:
                data = buf[:n]
                del buf[: n + 1]
                if 0 < n <= MAX_WIRE + 4:
                    try:
                        yield uncobs(data)
                    except ValueError:
                        continue
            if len(buf) > MAX_WIRE + 4:
                buf.clear()


@dataclass(frozen=True)
class Window:
    version: int
    epoch: int
    peer: int
    total: int
    capacity: int
    first: int
    mask: int
    request: int

    def command(self):
        return f"READ{self.version} {self.peer} {self.epoch} {self.request} {self.first} {self.mask}"

    def parse(self, raw):
        if (
            not HEADER.size + 4 <= len(raw) <= MAX_WIRE
            or zlib.crc32(raw[:-4]) != CHECK.unpack_from(raw, len(raw) - 4)[0]
        ):
            raise ValueError("外层校验错误")
        magic, ver, peer, kind, n, epoch, req, start, index, count, cap, size = (
            HEADER.unpack_from(raw)
        )
        if (
            magic != b"CSB2"
            or ver != self.version
            or req != self.request
            or peer != self.peer
            or start != self.first
        ):
            raise ValueError("非本批回复")
        if epoch != self.epoch or (count, cap) != (self.total, self.capacity):
            raise RuntimeError("冻结缓存的代次、容量或帧数发生变化")
        if (
            size != len(raw) - HEADER.size - 4
            or kind != int(not self.mask)
            or n != int(bool(self.mask))
        ):
            raise ValueError("回复长度或记录数有误")
        if not self.mask:
            if index != QUERY or size:
                raise ValueError("冻结应答有误")
            return QUERY, None
        bit = index - self.first
        if not 0 <= bit < 16 or index >= count or not self.mask & (1 << bit):
            raise ValueError("缓存索引不在请求范围内")
        return index, unpack_frame(raw[HEADER.size : -4], self.epoch)


class Reader:
    def __init__(self, port, epoch, version, stats, alive, window=16, rpc=exchange):
        self.port, self.epoch, self.version = port, epoch, version
        self.window = 1 if version == 2 else window
        if self.window not in (1, 2, 4, 8, 16):
            raise ValueError("回传窗口超出范围")
        self.rpc, self.stats, self.alive = rpc, stats, alive
        self.rtt = 0.065
        self.serial = secrets.randbits(31)
        stats.update(
            protocol=PROTOCOL[version],
            window=self.window,
            lanes={},
            bad_replies=0,
            duplicates=0,
        )

    def check(self):
        if not self.alive():
            raise TimeoutError("回传中断")

    def block(self, role, peer, count, cap, first, width):
        stats = self.stats
        lane = stats["lanes"][role]
        missing = set(range(first, first + width)) if width else {QUERY}
        pending = {}
        prefix = first
        for attempt in range(4):
            self.check()
            self.serial = self.serial % 0xFFFFFFFF + 1
            mask = sum(1 << (idx - first) for idx in missing) if width else 0
            request = Window(
                self.version, self.epoch, peer, count, cap, first, mask, self.serial
            )
            stats["requests"] += 1
            if attempt:
                lane["retries"] += len(missing)
                stats["retries"] += len(missing)
            start = time.monotonic_ns()
            timeout = min(0.55, max(0.085, self.rtt * 2.5, 0.05 + 0.010 * len(missing)))
            for data in self.rpc(
                self.port, request.command(), time.monotonic() + timeout, self.alive
            ):
                self.check()
                stats["reply_bytes"] += len(data)
                tick = time.monotonic_ns()
                try:
                    index, row = request.parse(data)
                except ValueError:
                    stats["bad_replies"] += 1
                    continue
                finally:
                    stats["decode_ns"] += time.monotonic_ns() - tick
                if index not in missing:
                    stats["duplicates"] += 1
                    continue
                missing.remove(index)
                if row is not None:
                    stats["frames"] += 1
                    lane["verified"] += 1
                    pending[index] = row
                    while prefix in pending:
                        yield pending.pop(prefix)
                        prefix += 1
                        lane["prefix"] = prefix
                if not missing:
                    break
            elapsed = time.monotonic_ns() - start
            stats["request_ns"] += elapsed
            stats["slowest_ns"] = max(stats["slowest_ns"], elapsed)
            if not missing:
                if not attempt:
                    self.rtt = 0.8 * self.rtt + 0.2 * elapsed / 1e9
                return
            self.rtt = min(0.22, self.rtt * 1.5)
        self.check()
        lane["missing"] = sorted(missing)
        what = f"缓存索引 {sorted(missing)}" if width else "冻结确认"
        raise TimeoutError(f"{role} 路{what}补读 3 次仍未收到有效回复")

    def stream(self, buffered, capacities, pressure=lambda: False):
        for r, (i, n) in buffered.items():
            self.stats["lanes"][r] = {
                "total": n,
                "verified": 0,
                "prefix": 0,
                "retries": 0,
            }
            yield from self.block(r, i, n, capacities[r], n, 0)
        pos = dict.fromkeys(buffered, 0)
        width = self.window
        while any(pos[r] < n for r, (_, n) in buffered.items()):
            if pressure():
                width = max(1, width // 2)
            else:
                width = min(self.window, width * 2)
            self.stats["current_window"] = width
            for r, (i, n) in buffered.items():
                size = min(width, n - pos[r])
                if size:
                    for row in self.block(r, i, n, capacities[r], pos[r], size):
                        yield r, row
                    pos[r] += size
