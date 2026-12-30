"""ESR2 20 MSa/s experimental receiver. Raw storage is indexed, never zero-filled."""

import hashlib
import heapq
import json
import os
import shutil
import struct
import threading
from collections import OrderedDict
from pathlib import Path
from queue import Empty, Full, Queue

HEADER = struct.Struct("<4sHHIIQQ")
RATE = 20_000_000
CENTER = 2_462_000_000
PAIRS = 672
PAYLOAD = PAIRS * 2
PACKET = HEADER.size + PAYLOAD
RESERVE = 32 * 1024 * 1024
# Shared by the S31-ESR2-UART/1 receiver and offline transport evidence checks.
TERMINAL_STATUSES = frozenset(
    {
        "OK",
        "CANCELLED",
        "LEASE",
        "TIMEOUT",
        "LINK",
        "UART",
        "TX_DROP",
        "RING_FULL",
        "DMA_SEQUENCE",
        "DMA_TIMEOUT",
        "DMA_OVERRUN",
        "FIFO_OVERFLOW",
    }
)


class LatestPreview:
    """Lossy single-slot preview mailbox, polled by the UI independently of persistence."""

    def __init__(self):
        self.paused = threading.Event()
        self._mail = Queue(maxsize=1)
        self._next = 0
        self.skipped = 0

    def publish(self, first, raw):
        if self.paused.is_set() or first < self._next:
            return
        self._next = first + RATE // 4
        try:
            self._mail.put_nowait((first, raw))
        except Full:
            if self.take() is not None:
                self.skipped += 1
            self._mail.put_nowait((first, raw))

    def take(self):
        try:
            return self._mail.get_nowait()
        except Empty:
            return None


class StreamArchive:
    """One ESR2 epoch. Finalize once, even after cancellation or a receive fault.

    File offsets count stored bytes only. Sample coordinates are absolute within
    an epoch. A gap can have a non-packet length after a dropped DMA descriptor.
    """

    fixed_packet_window = False

    def __init__(
        self,
        directory,
        epoch,
        *,
        max_bytes,
        order,
        window=64,
        preview=None,
        free_bytes=lambda p: shutil.disk_usage(p).free,
    ):
        if (
            type(epoch) is not int
            or not 0 <= epoch < 2**32
            or order not in ("IQ", "QI")
            or type(window) is not int
            or not 1 <= window <= 4096
            or type(max_bytes) is not int
            or max_bytes < PAYLOAD
        ):
            raise ValueError("ESR2 实例、重排窗口、分量顺序或容量无效")
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        if free_bytes(self.directory) < max_bytes * 5 // 4 + RESERVE:
            raise OSError("ESR2 本地暂存磁盘余量不足")
        self._free = free_bytes
        self.epoch = epoch
        self._max = max_bytes
        self._window = window
        self._pending = {}
        self._heap = []
        self._recent = OrderedDict()
        self._preview = preview
        self._expected = 0
        self._origin_us = None
        self._high = -1
        self._first = None
        self._segment = None
        self._sha = hashlib.sha256()
        self._closed = False
        self._raw = (self.directory / "samples.iq8").open("xb", buffering=1024 * 1024)
        try:
            self._index = (self.directory / "index.jsonl").open("x", encoding="utf-8")
        except BaseException:
            self._raw.close()
            raise
        self.report = {
            "schema": "esr2-spool/1",
            "epoch": epoch,
            "order": order,
            "order_verified": False,
            "center_hz": CENTER,
            "rate_hz": RATE,
            "recorded_pairs": 0,
            "longest_pairs": 0,
            "gaps": 0,
            "missing_pairs": 0,
            "duplicates": 0,
            "reordered": 0,
            "late": 0,
            "other_epoch": 0,
            "malformed": 0,
            "complete": False,
        }

    def _event(self, **data):
        line = json.dumps(data, separators=(",", ":")) + "\n"
        if self._index.write(line) != len(line):
            raise OSError("ESR2 索引写入不完整")

    def _close_span(self):
        if self._segment is not None:
            self._event(
                kind="segment",
                first_sample=self._segment,
                end_exclusive=self._expected,
                first_time_us=self._origin_us + self._segment // 20,
                byte_offset=2
                * (self.report["recorded_pairs"] - (self._expected - self._segment)),
            )
            self._segment = None

    def _gap(self, end):
        if self._expected < end:
            self._close_span()
            self._event(kind="gap", first_missing=self._expected, end_exclusive=end)
            self.report["gaps"] += 1
            self.report["missing_pairs"] += end - self._expected
            self._expected = end

    def _commit(self):
        first = heapq.heappop(self._heap)
        self._store(first, self._pending.pop(first))

    def _store(self, first, payload):
        if first < self._expected:
            raise ValueError("ESR2 数据段重叠")
        n = self.report["recorded_pairs"]
        if (n + PAIRS) * 2 > self._max:
            raise OSError("ESR2 达到原始字节上限")
        if n % (PAIRS * 1024) == 0 and self._free(self.directory) <= RESERVE:
            raise OSError("ESR2 磁盘达到停止水位")
        self._gap(first)
        if self._raw.write(payload) != PAYLOAD:
            raise OSError("ESR2 原始数据写入不完整")
        if self._first is None:
            self._first = first
        if self._segment is None:
            self._segment = first
        self._sha.update(payload)
        self._expected = first + PAIRS
        self.report["recorded_pairs"] += PAIRS
        self.report["longest_pairs"] = max(
            self.report["longest_pairs"], self._expected - self._segment
        )
        self._recent[first] = payload
        if len(self._recent) > self._window:
            self._recent.popitem(last=False)
        if self._preview is not None:
            self._preview.publish(first, payload)

    def feed(self, datagram: bytes):
        if self._closed or "error" in self.report:
            raise RuntimeError("该 ESR2 录制已停止")
        try:
            self._accept(datagram)
        except (ValueError, OSError) as exc:
            self.report["error"] = str(exc)
            raise

    def _accept(self, data):
        if len(data) != PACKET:
            self.report["malformed"] += 1
            return
        magic, version, bits, epoch, rate, first, tick = HEADER.unpack_from(data)
        if (magic, version, bits, rate) != (b"ESR2", 2, 8, RATE):
            self.report["malformed"] += 1
            return
        if epoch != self.epoch:
            self.report["other_epoch"] += 1
            return
        if self.fixed_packet_window and (
            first % PAIRS or first + PAIRS > self._max // 2
        ):
            raise ValueError("S31 报文超出本次样本窗口")
        # The upstream receiver stamps start_us + floor(sample / 20).
        origin = tick - first // 20
        if self._origin_us is None:
            self._origin_us = origin
        if origin < 0 or origin != self._origin_us:
            raise ValueError("ESR2 同一实例样本时基突变")
        payload = data[HEADER.size :]
        previous = self._recent.get(first) or self._pending.get(first)
        if previous is not None:
            if previous != payload:
                raise ValueError("ESR2 同序号数据冲突")
            self.report["duplicates"] += 1
            return
        if first < self._expected:
            if first + PAIRS > self._expected:
                raise ValueError("ESR2 数据段重叠")
            self.report["late"] += 1
            return
        if first < self._high:
            self.report["reordered"] += 1
        self._high = max(self._high, first)
        # The usual next packet can go straight to the buffered file. Keep
        # the heap only for holes, retaining overlap and duplicate checks.
        if first == self._expected:
            self._store(first, payload)
        else:
            heapq.heappush(self._heap, first)
            self._pending[first] = payload
        while self._heap and (
            self._heap[0] <= self._expected or len(self._heap) > self._window
        ):
            self._commit()

    def _publish_status(self, status):
        # The final name is the commit point. Never expose a partial JSON file
        # or replace evidence that was already present in the spool.
        data = json.dumps(
            status, ensure_ascii=False, indent=2, allow_nan=False
        ).encode()
        pending = self.directory / ".status.json.pending"
        target = self.directory / "status.json"
        handle = pending.open("xb")
        try:
            with handle:
                if handle.write(data) != len(data):
                    raise OSError("ESR2 状态写入不完整")
                handle.flush()
                os.fsync(handle.fileno())
            if pending.read_bytes() != data:
                raise OSError("ESR2 状态回读不符")
            if os.name == "nt":
                os.rename(pending, target)
            else:
                os.link(pending, target)
        finally:
            pending.unlink(missing_ok=True)

    def finish(self, *, expected_end=None, error=None, evidence=None):
        """expected_end is an independently verified sample count, never a wall clock estimate."""
        if self._closed:
            if "finalize_error" in self.report:
                raise OSError("ESR2 归档未完成，禁止复用失败的收尾结果")
            return self.report
        self._closed = True
        stats = self.report
        writer_ok = "error" not in stats
        if error:
            stats.setdefault("error", str(error))
        try:
            with self._raw, self._index:
                if writer_ok:
                    while self._heap:
                        self._commit()
                if not stats["recorded_pairs"]:
                    stats.setdefault("error", "未收到有效 ESR2 数据")
                if expected_end is not None:
                    if type(expected_end) is not int or expected_end < self._expected:
                        raise ValueError("ESR2 收尾样本计数不一致")
                    self._gap(expected_end)
                self._close_span()
                for handle in (self._raw, self._index):
                    handle.flush()
                    os.fsync(handle.fileno())
        except BaseException as exc:
            stats.setdefault("error", str(exc))
            stats["finalize_error"] = str(exc)
            raise
        finally:
            stats.update(
                first_sample=self._first,
                start_known=self._first == 0,
                expected_end=expected_end,
                end_known=expected_end is not None,
                sha256=self._sha.hexdigest(),
                recorded_seconds=stats["recorded_pairs"] / RATE,
                longest_seconds=stats["longest_pairs"] / RATE,
                preview_skipped=self._preview.skipped if self._preview else 0,
                evidence=evidence or {},
            )
            complete = (
                self._first == 0
                and expected_end == stats["recorded_pairs"]
                and not any(stats[k] for k in ("malformed", "late", "gaps"))
                and "error" not in stats
            )
            try:
                self._publish_status({**stats, "complete": complete})
            except BaseException as exc:
                stats.setdefault("error", str(exc))
                stats["finalize_error"] = str(exc)
                raise
            stats["complete"] = complete
        return stats
