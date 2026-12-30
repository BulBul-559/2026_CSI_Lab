"""Bounded cache reads. The receiver index is local to a lane, never a pair ID."""

import secrets
import struct
import time
import zlib
from dataclasses import dataclass

from .capacity import CACHE_TARGET, cache_slots
from .hardware.transport import unpack_frame

HEADER = struct.Struct("<4sBBBBIIHHHHH")
CHECK = struct.Struct("<I")
QUERY = 65535
MAX_WIRE = 600
MAX_SLOTS = cache_slots(CACHE_TARGET)
MAX_ATTEMPTS = 4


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
    epoch: int
    peer: int
    total: int | None
    capacity: int | None
    first: int
    mask: int
    request: int

    def command(self):
        return f"READ3 {self.peer} {self.epoch} {self.request} {self.first} {self.mask}"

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
            or ver != 3
            or req != self.request
            or peer != self.peer
            or start != self.first
        ):
            raise ValueError("非本批回复")
        if (
            epoch != self.epoch
            or not 0 <= count <= cap <= MAX_SLOTS
            or (self.first != QUERY and (count, cap) != (self.total, self.capacity))
        ):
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
            return QUERY, (count, cap) if self.first == QUERY else None
        bit = index - self.first
        if not 0 <= bit < 16 or index >= count or not self.mask & (1 << bit):
            raise ValueError("缓存索引不在请求范围内")
        return index, unpack_frame(raw[HEADER.size : -4], self.epoch)


def query_cache(port, peer, epoch, alive=lambda: True, rpc=exchange):
    """Read counts without freezing, clearing or consuming any cache slot."""
    for _ in range(3):
        if not alive():
            raise TimeoutError("回传中断")
        req = Window(epoch, peer, None, None, QUERY, 0, secrets.randbits(32) or 1)
        for packet in rpc(port, req.command(), time.monotonic() + 0.25, alive):
            if not alive():
                raise TimeoutError("回传中断")
            try:
                _, (count, capacity) = req.parse(packet)
            except ValueError:
                continue
            return {"count": count, "capacity": capacity}
    raise TimeoutError(f"无线接收板 {peer} 未响应 RANGE 状态查询，请检查供电和固件")


def transfer_stats(cached=True):
    return {
        "protocol": "RANGE" if cached else "wired",
        "requests": 0,
        "retries": 0,
        "request_ns": 0,
        "slowest_ns": 0,
        "reply_bytes": 0,
        "decode_ns": 0,
        "frames": 0,
    }


class Reader:
    def __init__(self, port, epoch, stats, alive, window=16, rpc=exchange):
        self.port, self.epoch = port, epoch
        if window not in (1, 2, 4, 8, 16):
            raise ValueError("回传窗口超出范围")
        self.window = self.width = window
        self.clean = 0
        self.rpc, self.stats, self.alive = rpc, stats, alive
        self.rtt = 0.065
        self.serial = secrets.randbits(31)
        stats.update(
            protocol="RANGE",
            window=window,
            current_window=window,
            min_window=window,
            shrinks=0,
            lanes={},
            bad_replies=0,
            duplicates=0,
        )

    def check(self):
        if not self.alive():
            raise TimeoutError("回传中断")

    def shrink(self):
        self.clean = 0
        if self.width > 1:
            self.width //= 2
            self.stats["shrinks"] += 1
            self.stats["min_window"] = min(self.width, self.stats["min_window"])
            self.stats["current_window"] = self.width

    def request(self, req, wanted):
        stats = self.stats
        stats["requests"] += 1
        start = time.monotonic_ns()
        timeout = min(0.55, max(0.085, self.rtt * 2.5, 0.05 + 0.010 * len(wanted)))
        try:
            for data in self.rpc(
                self.port, req.command(), time.monotonic() + timeout, self.alive
            ):
                self.check()
                stats["reply_bytes"] += len(data)
                tick = time.monotonic_ns()
                try:
                    index, row = req.parse(data)
                except ValueError:
                    stats["bad_replies"] += 1
                    continue
                finally:
                    stats["decode_ns"] += time.monotonic_ns() - tick
                if index not in wanted:
                    stats["duplicates"] += 1
                    continue
                wanted.remove(index)
                yield index, row
                if not wanted:
                    break
        finally:
            elapsed = time.monotonic_ns() - start
            stats["request_ns"] += elapsed
            stats["slowest_ns"] = max(stats["slowest_ns"], elapsed)
        if not wanted:
            self.rtt = 0.8 * self.rtt + 0.2 * elapsed / 1e9

    def block(self, role, peer, count, cap, first, width):
        lane = self.stats["lanes"][role]
        missing = set(range(first, first + width)) if width else {QUERY}
        pending = {}
        prefix = first
        for attempt in range(MAX_ATTEMPTS):
            # Partition the outstanding bitmap by span, not population. Even
            # widely spaced holes are each requested at most once per pass.
            todo = missing.copy()
            while todo:
                self.check()
                start = min(todo) if width else first
                wanted = (
                    {i for i in todo if i < start + self.width} if width else {QUERY}
                )
                todo -= wanted
                mask = sum(1 << (i - start) for i in wanted) if width else 0
                self.serial = self.serial % 0xFFFFFFFF + 1
                req = Window(self.epoch, peer, count, cap, start, mask, self.serial)
                if attempt:
                    lane["retries"] += len(wanted)
                    self.stats["retries"] += len(wanted)
                for index, row in self.request(req, wanted):
                    missing.remove(index)
                    if row is not None:
                        self.stats["frames"] += 1
                        lane["verified"] += 1
                        pending[index] = row
                        while prefix in pending:
                            self.check()
                            lane["prefix"] = prefix + 1
                            yield pending.pop(prefix)
                            prefix += 1
            self.check()
            if not missing:
                if width and not attempt:
                    self.clean += 1
                    if self.clean >= 8:
                        self.width = min(self.window, self.width * 2)
                        self.stats["current_window"] = self.width
                        self.clean = 0
                return
            self.shrink()
            self.rtt = min(0.22, self.rtt * 1.5)
        lane["missing"] = sorted(missing)
        what = f"缓存索引 {sorted(missing)}" if width else "冻结确认"
        raise TimeoutError(f"{role} 路{what}补读 3 次仍未收到有效回复，已停止回传")

    def stream(self, buffered, capacities, pressure=lambda: False):
        for r, (i, n) in buffered.items():
            if not 0 <= n <= capacities[r] <= MAX_SLOTS:
                raise ValueError(f"{r} 路缓存数量无效")
            self.stats["lanes"][r] = {
                "total": n,
                "verified": 0,
                "prefix": 0,
                "retries": 0,
            }
            yield from self.block(r, i, n, capacities[r], n, 0)
        pos = dict.fromkeys(buffered, 0)
        while any(pos[r] < n for r, (_, n) in buffered.items()):
            if pressure():
                self.shrink()
            for r, (i, n) in buffered.items():
                size = min(self.width, n - pos[r])
                if size:
                    for row in self.block(r, i, n, capacities[r], pos[r], size):
                        yield r, row
                    pos[r] += size
