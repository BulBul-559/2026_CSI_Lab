"""Experimental S31 Ethernet transport. Caller owns an idle, dedicated ESR2 board."""

import json
import socket
import threading
import time
from collections import deque
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address

from .iq_stream import CENTER, RATE, StreamArchive

DROPS = ("capture_overruns", "ring_drops", "transport_drops")
BATCH = 32
QUEUE_PACKETS = 8192
SOCKET_BUFFER = 16 * 1024 * 1024


def control(board, local, **command):
    connection = HTTPConnection(board, source_address=(local, 0), timeout=3)
    try:
        connection.request(
            "POST", "/api/rx", json.dumps(command), {"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        result = json.loads(response.read(16384))
        if response.status != 200 or not isinstance(result, dict) or "error" in result:
            raise RuntimeError(f"ESR2 控制请求失败 · {command['op']}")
        return result
    finally:
        connection.close()


def _validate(status, board, transport, *, configured=True):
    expected = {
        "product": "ESP-SDR RX",
        "ip": board,
        "protocol": 2,
        "ethernet_mbps": 1000,
        "transport": transport,
    }
    if configured:
        expected.update(rate=RATE, frequency=CENTER)
    if any(status.get(k) != v for k, v in expected.items()):
        raise ValueError("ESR2 设备、千兆链路、占用或采样配置检查失败")
    if any(type(status.get(k)) is not int or status[k] < 0 for k in (*DROPS, "epoch")):
        raise ValueError("ESR2 设备计数器无效")


class _Mailbox:
    """Single writer, single reader. Bound *datagrams*, including short batches."""

    def __init__(self):
        self._ready = threading.Condition()
        self._batches = deque()
        self._closed = False
        self._depth = 0
        self.peak = 0

    def put(self, batch):
        with self._ready:
            if self._closed:
                return 0
            count = min(QUEUE_PACKETS - self._depth, len(batch))
            if count:
                self._depth += count
                self.peak = max(self.peak, self._depth)
                self._batches.append(
                    (
                        time.monotonic_ns(),
                        batch if count == len(batch) else batch[:count],
                    )
                )
                self._ready.notify()
            return count

    def close(self):
        with self._ready:
            self._closed = True
            self._ready.notify()

    def __iter__(self):
        while True:
            with self._ready:
                while not self._batches and not self._closed:
                    self._ready.wait()
                if not self._batches:
                    return
                enqueued, batch = self._batches.popleft()
                self._depth -= len(batch)
            # Never hold the lock during parsing, writing or preview publication.
            yield enqueued, batch


class _Pipeline:
    """Network and disk workers are independent of the control/stop path."""

    def __init__(self, sock, board, archive, *, connected=False, requested_buffer=None):
        self.sock = sock
        self.board = board
        self.archive = archive
        self.queue = _Mailbox()
        # Only the fixed-address bench has called socket.connect(), which
        # filters the peer in the kernel. Legacy streams still check recvfrom.
        self._recv = getattr(sock, "recv", None) if connected else None
        self.done = threading.Event()
        self._aborted = threading.Event()
        self._detached = threading.Event()
        self.terminal = threading.Event()
        self.drained = threading.Event()
        self.fault = threading.Event()
        self.receiver = threading.Thread(
            target=self._receive, name="esr2-udp", daemon=True
        )
        self.writer = threading.Thread(target=self._write, name="esr2-disk")
        self.errors = {}
        try:
            actual = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        except (AttributeError, OSError):
            actual = None
        self.stats = {
            "schema": "esr2-host/1",
            "requested_buffer_bytes": requested_buffer,
            "socket_buffer_bytes": actual
            if type(actual) is int and actual > 0
            else None,
            "batch_packets": BATCH,
            "queue_capacity_packets": QUEUE_PACKETS,
            "foreign_packets": 0,
            "host_overflows": 0,
            "overflow_packets": 0,
            "received_packets": 0,
            "enqueued_packets": 0,
            "processed_packets": 0,
            "batches": 0,
            "peak_queue_wait_us": 0,
            "peak_batch_process_us": 0,
        }
        self._first_ns = self._last_rx_ns = self._last_processed_ns = None
        self._requested_ns = self._end_ns = self._idle_ns = None
        self._at_end = None
        self._max_pause_ns = 0
        self.last_packet = None

    def note_start(self):
        """Mark the host command, not the board's sampling epoch."""
        self._requested_ns = time.monotonic_ns()

    def _enqueue(self, batch):
        count = self.queue.put(batch)
        self.stats["enqueued_packets"] += count
        self.stats["batches"] += int(count > 0)
        if count < len(batch):
            self.stats["host_overflows"] += 1
            self.stats["overflow_packets"] += len(batch) - count
            self.errors["udp"] = "ESR2 主机接收队列溢出"
            self.fault.set()

    def _receive(self):
        batch = []
        try:
            while not self.done.is_set() and not self.fault.is_set():
                after_end = self.terminal.is_set()
                try:
                    if self._recv is not None:
                        data = self._recv(2048)
                    else:
                        data, (peer, _) = self.sock.recvfrom(2048)
                        if peer != self.board:
                            self.stats["foreign_packets"] += 1
                            continue
                    if self._aborted.is_set():
                        break  # shutdown() may wake a blocked UDP read with b""
                except TimeoutError:
                    if self._aborted.is_set():
                        break
                    if batch:
                        self._enqueue(batch)
                        batch = []
                    # An idle read begun before END may have already expired
                    # just as the serial reply reached the control thread.
                    if after_end:
                        self._idle_ns = time.monotonic_ns()
                        self.drained.set()
                        return
                    continue
                now = time.monotonic_ns()
                if self._first_ns is None:
                    self._first_ns = now
                elif now - self._last_rx_ns > self._max_pause_ns:
                    self._max_pause_ns = now - self._last_rx_ns
                self._last_rx_ns = now
                self.stats["received_packets"] += 1
                batch.append(data)
                if len(batch) == BATCH:
                    self._enqueue(batch)
                    batch = []
        except Exception as exc:  # noqa: BLE001 - report every receiver failure to control
            if not self._aborted.is_set():
                self.errors["udp"] = (
                    str(exc)
                    if isinstance(exc, OSError) and str(exc)
                    else f"ESR2 接收线程异常（{type(exc).__name__}）"
                )
                self.fault.set()
        finally:
            if not self._detached.is_set():
                if batch:
                    self._enqueue(batch)
                self.queue.close()

    def _write(self):
        processed = 0
        try:
            for queued, batch in self.queue:
                start = time.monotonic_ns()
                self.stats["peak_queue_wait_us"] = max(
                    self.stats["peak_queue_wait_us"], (start - queued) // 1000
                )
                before = self.archive.report["recorded_pairs"]
                for data in batch:
                    self.archive.feed(data)
                    processed += 1
                self._last_processed_ns = time.monotonic_ns()
                self.stats["peak_batch_process_us"] = max(
                    self.stats["peak_batch_process_us"],
                    (self._last_processed_ns - start) // 1000,
                )
                if before != self.archive.report["recorded_pairs"]:
                    self.last_packet = time.monotonic()
        except Exception as exc:  # noqa: BLE001 - report every writer failure to control
            message = (
                str(exc)
                if isinstance(exc, (ValueError, OSError, RuntimeError)) and str(exc)
                else f"ESR2 归档线程异常（{type(exc).__name__}）"
            )
            self.errors["archive"] = message
            # A failed writer may have modified its reordering state. Do not
            # retry any pending writes in finish(), even on unexpected errors.
            self.archive.report.setdefault("error", message)
            self.fault.set()
        finally:
            self.stats["processed_packets"] = processed

    def drain(self, timeout):
        """After board END, consume already queued UDP until an idle read."""
        # Snapshot the worker count as the host observes END. This boundary
        # does not distinguish packets already buffered in the OS or NIC.
        self._end_ns = time.monotonic_ns()
        self._at_end = self.stats["received_packets"]
        self.terminal.set()
        until = time.monotonic() + timeout
        while not self.fault.is_set() and not self.drained.is_set():
            left = until - time.monotonic()
            if left <= 0:
                self.errors["drain"] = "ESR2 停发后仍有未读报文"
                return
            self.drained.wait(min(0.05, left))

    def close(self):
        self.done.set()
        if self.receiver.ident is not None:
            self.receiver.join(0.30)
            if self.receiver.is_alive():
                # Several 50 ms read deadlines elapsed. Never wait indefinitely
                # on a broken driver, and never count shutdown as an idle END.
                self._aborted.set()
                self.errors["shutdown"] = "ESR2 套接字读取超时，强制关闭"
                self.fault.set()
                try:
                    self.sock.shutdown(socket.SHUT_RD)
                except (OSError, AttributeError):
                    pass  # Unconnected legacy sockets may reject shutdown.
                try:
                    self.sock.close()
                except (OSError, AttributeError):
                    self.errors["shutdown"] = "ESR2 套接字关闭未确认"
                self.receiver.join(1)
                if self.receiver.is_alive():
                    self._detached.set()
                    self.errors["shutdown"] = "ESR2 接收线程未确认退出"
        self.queue.close()
        if self.writer.ident is not None:
            self.writer.join()
        stats = self.stats
        # A successful feed can hold a datagram behind a gap. finish() normally
        # commits the pending tail, but a failed writer cannot safely do so.
        pending = len(self.archive._pending)
        stats.update(
            queue_peak_packets=self.queue.peak,
            aborted_packets=stats["received_packets"]
            - stats["enqueued_packets"]
            - stats["overflow_packets"],
            unprocessed_packets=stats["enqueued_packets"] - stats["processed_packets"],
            reorder_pending_before_finish=pending,
            reorder_abandoned_packets=pending if "error" in self.archive.report else 0,
            start_to_first_us=(self._first_ns - self._requested_ns) // 1000
            if self._requested_ns is not None
            and self._first_ns is not None
            and self._first_ns >= self._requested_ns
            else None,
            received_at_end=self._at_end,
            received_after_end=stats["received_packets"] - self._at_end
            if self._at_end is not None
            else None,
            drain_idle_us=(self._idle_ns - self._end_ns) // 1000
            if self._idle_ns is not None
            else None,
            drain_complete=(
                self.drained.is_set()
                and not self.fault.is_set()
                and "drain" not in self.errors
            )
            if self._at_end is not None
            else None,
            max_receive_gap_us=self._max_pause_ns // 1000,
            receive_span_us=(self._last_rx_ns - self._first_ns) // 1000
            if self._first_ns is not None
            else None,
            processing_span_us=(self._last_processed_ns - self._first_ns) // 1000
            if self._last_processed_ns is not None
            else None,
        )


def receive(
    board,
    local,
    directory,
    seconds,
    *,
    order,
    cancel=None,
    preview=None,
    request=control,
    socket_factory=socket.socket,
):
    """Record one explicit wired session. Return a diagnostic report, never publish it.

    Even a gapless capture on this firmware lacks the final source sample count.
    The stop control and resulting counter deltas survive cancellation.
    """
    board, local = str(IPv4Address(board)), str(IPv4Address(local))
    if board == local or "0.0.0.0" in (board, local) or not 0.02 <= seconds <= 600:
        raise ValueError("请指定对端和本机网口 IPv4、0.02 至 600 秒的时长")
    if order not in ("IQ", "QI"):
        raise ValueError("须明确分量显示顺序")
    cancel = cancel or threading.Event()
    if cancel.is_set():
        raise InterruptedError("ESR2 启动已取消")
    before = request(board, local, op="status")
    _validate(before, board, "idle", configured=False)
    with socket_factory(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER)
        sock.bind((local, 0))
        sock.settimeout(0.05)
        config = request(
            board, local, op="configure", frequency=CENTER, rate=RATE, bandwidth=0
        )
        _validate(config, board, "idle")
        epoch = (config["epoch"] + 1) % (2**32)
        # Leave room for samples arriving during both control exchanges.
        archive = StreamArchive(
            directory,
            epoch,
            max_bytes=int((seconds + 6) * RATE * 2),
            order=order,
            preview=preview,
        )
        pipe = _Pipeline(sock, board, archive, requested_buffer=SOCKET_BUFFER)
        evidence = {
            "board": board,
            "local": local,
            "requested_seconds": seconds,
            "configured": config,
            "stop_confirmed": False,
            "host": pipe.stats,
            "faults": pipe.errors,
        }
        requested = False
        try:
            pipe.writer.start()
            pipe.receiver.start()
            if cancel.is_set() or pipe.fault.is_set():
                raise InterruptedError("ESR2 启动已取消")
            pipe.note_start()
            requested = True
            started = request(board, local, op="start", port=sock.getsockname()[1])
            evidence["started"] = started
            _validate(started, board, "ethernet")
            if started["epoch"] != epoch:
                raise ValueError("ESR2 流实例与配置回执不一致")
            start = time.monotonic()
            while not pipe.fault.is_set():
                now = time.monotonic()
                if cancel.is_set():
                    evidence["cancelled"] = True
                    break
                if now - start >= seconds:
                    break
                if now - (pipe.last_packet or start) > 1:
                    pipe.errors["stalled"] = "超过 1 秒未落入有效数据"
                    break
                pipe.fault.wait(min(0.05, seconds - (now - start)))
        except BaseException as exc:
            pipe.errors["control"] = str(exc) or type(exc).__name__
            raise
        finally:
            if requested:
                try:
                    stopped = request(board, local, op="stop")
                    evidence["stopped"] = stopped
                    _validate(stopped, board, "idle")
                    if stopped["epoch"] != (epoch + 1) % (2**32) or any(
                        stopped[k] < config[k] for k in DROPS
                    ):
                        raise ValueError("ESR2 停止回执实例或计数异常")
                    evidence["board_drops"] = {k: stopped[k] - config[k] for k in DROPS}
                    evidence["stop_confirmed"] = True
                    pipe.drain(3.0)
                except (OSError, ValueError, RuntimeError, HTTPException) as exc:
                    pipe.errors["stop"] = f"未确认停止，请核对板端状态 · {exc}"
                except Exception as exc:  # noqa: BLE001 - always close both workers after client failure
                    pipe.errors["stop"] = (
                        f"未确认停止，请核对板端状态（{type(exc).__name__}）"
                    )
            pipe.close()
            archive.finish(error=" / ".join(pipe.errors.values()), evidence=evidence)
    return archive.report
