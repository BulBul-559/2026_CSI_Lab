"""Transport-independent IQB1 snapshot framing and selective retransmission model.

No radio commands or capabilities are enabled here. An authenticated channel and
a lease on exactly one physical board are prerequisites at the transport layer.
CRC32 detects damage, not authorization. All offsets and lengths count bytes.

Little endian: magic[4], segment tag[16], block number, offset, length, CRC32.
The four uint32 fields make the header 36 bytes. The CRC covers the preceding
header and payload. The tag correlates the complete binding, not just a round.
"""

import hashlib
import json
import os
import struct
import threading
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

HEADER = struct.Struct("<4s16sIIII")
MAX_PAYLOAD = 1024 * 1024
MAX_BYTES = 2 * 8_257_536
MAX_WINDOW = 32


def payload_limit(sender_mtu: int, receiver_mtu: int, *, envelope: int = 0) -> int:
    """Subtract negotiated outer framing, then fit whole IQ8 pairs into a block."""
    if (
        any(type(n) is not int for n in (sender_mtu, receiver_mtu, envelope))
        or envelope < 0
    ):
        raise ValueError("IQB1 帧预算无效")
    room = min(sender_mtu, receiver_mtu) - envelope - HEADER.size
    if room < 2:
        raise ValueError("IQB1 载荷不足一个复样本")
    return min(MAX_PAYLOAD, room - room % 2)


@dataclass(frozen=True)
class Segment:
    session: str
    run: str
    round_id: str
    item: str
    segment: str
    device: str
    boot: str
    generation: int
    size: int
    payload: int

    def __post_init__(self):
        if not all(isinstance(v, str) and 0 < len(v) <= 128 for v in self._binding()):
            raise ValueError("IQB1 段身份不完整")
        if (
            type(self.generation) is not int
            or self.generation < 1
            or type(self.size) is not int
            or self.size % 2
            or not 2 <= self.size <= MAX_BYTES
            or type(self.payload) is not int
            or self.payload % 2
            or not 2 <= self.payload <= MAX_PAYLOAD
        ):
            raise ValueError("IQB1 代次、段长度或块容量无效")

    def _binding(self):
        return (
            self.session,
            self.run,
            self.round_id,
            self.item,
            self.segment,
            self.device,
            self.boot,
        )

    @property
    def tag(self):
        values = (*self._binding(), self.generation, self.size, self.payload)
        return hashlib.sha256(
            json.dumps(values, separators=(",", ":")).encode()
        ).digest()[:16]

    @property
    def count(self):
        return (self.size + self.payload - 1) // self.payload

    def length(self, offset):
        if (
            type(offset) is not int
            or not 0 <= offset < self.size
            or offset % self.payload
        ):
            raise ValueError("IQB1 分块偏移越界或未对齐")
        return min(self.payload, self.size - offset)


@dataclass(frozen=True)
class EndReceipt:
    """Independent source-side end evidence, after capture has stopped."""

    tag: bytes
    size: int
    crc32: int


@dataclass(frozen=True)
class Saved:
    """Acknowledgement from a trusted owner of a durable, verified copy."""

    tag: bytes
    sha256: str


class CorruptedBlock(ValueError):
    """Only damaged frames are repairable. Binding or content conflicts stop transfer."""


def encode(segment: Segment, offset: int, data: bytes) -> bytes:
    if len(data) != segment.length(offset):
        raise ValueError("IQB1 块长度与声明不符")
    prefix = HEADER.pack(
        b"IQB1", segment.tag, offset // segment.payload, offset, len(data), 0
    )[:-4]
    return prefix + struct.pack("<I", zlib.crc32(data, zlib.crc32(prefix))) + data


class SnapshotCache:
    """One frozen snapshot per physical board. Repeated reads never re-arm hardware."""

    def __init__(self, device: str, boot: str):
        self.device = device
        self.boot = boot
        self._segment = None
        self._raw = None
        self._last_saved = None
        self._last_generation = 0
        self._lock = threading.Lock()

    def hold(self, segment: Segment, raw: bytes) -> EndReceipt:
        with self._lock:
            if (segment.device, segment.boot) != (self.device, self.boot) or len(
                raw
            ) != segment.size:
                raise ValueError("IQB1 板卡、启动标识或段长度不符")
            if self._segment is not None:
                if self._segment != segment or raw != self._raw:
                    raise RuntimeError("上次 IQ 缓存尚未收到持久副本确认")
            elif segment.generation <= self._last_generation:
                raise ValueError("IQB1 缓存代次已过期")
            else:
                self._segment = segment
                self._raw = bytes(raw)
                self._last_generation = segment.generation
            return EndReceipt(segment.tag, segment.size, zlib.crc32(self._raw))

    def read(self, segment: Segment, offsets: tuple[int, ...]) -> list[bytes]:
        with self._lock:
            if segment != self._segment or not 1 <= len(offsets) <= MAX_WINDOW:
                raise ValueError("IQB1 缓存已释放、身份不符或窗口无效")
            return [
                encode(segment, p, self._raw[p : p + segment.length(p)])
                for p in offsets
            ]

    def release(self, ack: Saved):
        with self._lock:
            if self._last_saved is not None and ack == self._last_saved:
                return
            if (
                self._segment is None
                or ack.tag != self._segment.tag
                or ack.sha256 != hashlib.sha256(self._raw).hexdigest()
            ):
                raise ValueError("IQB1 持久副本确认不匹配，保留板端缓存")
            self._last_saved = ack
            self._segment = None
            self._raw = None


class BlockAssembler:
    """One owner and one bounded short segment. Reuse it across interrupted reads."""

    def __init__(self, segment: Segment):
        self.segment = segment
        self._tag = segment.tag
        self._buffer = bytearray(segment.size)
        self._present = bytearray(segment.count)
        self._front = 0
        self.duplicates = 0
        self.damaged = 0

    @property
    def confirmed(self):
        """End-exclusive byte offset of the contiguous prefix."""
        return min(self.segment.size, self._front * self.segment.payload)

    def received_prefix(self) -> bytes:
        """Retain only checked, contiguous blocks after a failed download."""
        return bytes(memoryview(self._buffer)[: self.confirmed])

    def missing(self, limit=MAX_WINDOW) -> tuple[int, ...]:
        """Offsets of individual missing blocks, never CSI frame numbers."""
        if type(limit) is not int or not 1 <= limit <= MAX_WINDOW:
            raise ValueError("IQB1 补读窗口无效")
        offsets = []
        start = self._front
        while len(offsets) < limit:
            pos = self._present.find(b"\0", start)
            if pos < 0:
                break
            offsets.append(pos * self.segment.payload)
            start = pos + 1
        return tuple(offsets)

    def accept(self, frame: bytes) -> int:
        """Return the cumulative ACK. Repeated identical data never overwrites a byte."""
        if len(frame) < HEADER.size or len(frame) > HEADER.size + self.segment.payload:
            raise ValueError("IQB1 数据帧长度无效")
        magic, tag, index, offset, length, crc = HEADER.unpack_from(frame)
        if magic != b"IQB1" or tag != self._tag:
            raise ValueError("IQB1 段标识或代次不匹配")
        if (
            self.segment.length(offset) != length
            or offset != index * self.segment.payload
            or len(frame) != HEADER.size + length
        ):
            raise ValueError("IQB1 序号、偏移或长度不一致")
        body = frame[HEADER.size :]
        if zlib.crc32(body, zlib.crc32(frame[: HEADER.size - 4])) != crc:
            self.damaged += 1
            raise CorruptedBlock("IQB1 块 CRC32 校验失败")
        if self._present[index]:
            if self._buffer[offset : offset + length] != body:
                raise ValueError("IQB1 已收块内容冲突")
            self.duplicates += 1
            return self.confirmed
        self._buffer[offset : offset + length] = body
        self._present[index] = 1
        while self._front < self.segment.count and self._present[self._front]:
            self._front += 1
        return self.confirmed

    def pull(
        self,
        request: Callable[[tuple[int, ...]], Iterable[bytes]],
        *,
        window=8,
        retries=3,
        cancel=None,
    ):
        """One bounded request per window. A transport must enforce its own I/O timeout."""
        if type(retries) is not int or not 0 <= retries <= 10:
            raise ValueError("IQB1 重试次数无效")
        attempts = 0
        while offsets := self.missing(window):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("IQB1 补读已停止")
            try:
                for i, frame in enumerate(request(offsets)):
                    if i >= 2 * len(offsets):
                        raise ValueError("IQB1 回复数量超出窗口")
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError("IQB1 补读已停止")
                    try:
                        self.accept(frame)
                    except CorruptedBlock:
                        continue
            except TimeoutError:
                pass
            if any(not self._present[p // self.segment.payload] for p in offsets):
                window = max(1, window // 2)
            if self.confirmed == offsets[0]:
                attempts += 1
                if attempts > retries:
                    raise TimeoutError(f"IQB1 补读耗尽，首个缺块偏移 {offsets[0]}")
            else:
                attempts = 0

    def verified(self, end: EndReceipt) -> bytes:
        if self.confirmed != self.segment.size:
            raise ValueError("IQB1 段仍有缺块")
        if end != EndReceipt(self._tag, self.segment.size, zlib.crc32(self._buffer)):
            raise ValueError("IQB1 段收尾证据或整段 CRC32 不符")
        return bytes(self._buffer)

    def save(self, path: Path, end: EndReceipt) -> Saved:
        """Only acknowledge a full verified segment after disk flush and readback."""
        raw = self.verified(end)
        digest = hashlib.sha256(raw).hexdigest()
        with path.open("xb") as output:
            if output.write(raw) != len(raw):
                raise OSError("IQB1 原始数据写入不完整")
            output.flush()
            os.fsync(output.fileno())
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise OSError("IQB1 持久副本摘要不符")
        return Saved(self._tag, digest)
