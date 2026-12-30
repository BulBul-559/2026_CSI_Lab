"""S31 dual-slot ESR2 UART control with receive-only, fixed-address Ethernet.

The caller holds the serial lease from the CSI preflight through recovery.
No mode switching or live capabilities are inferred by this module.
"""

import re
import socket
import sys
import time
from dataclasses import asdict

from .iq_mode import ModeInfo
from .iq_stream import PAIRS, RATE, TERMINAL_STATUSES, StreamArchive
from .iq_stream_net import _Pipeline

BOARD = "169.254.195.90"
LOCAL = "169.254.195.89"
PORT = 55031
SOCKET_BUFFER = 64 * 1024 * 1024
READY = re.compile(
    rb"@ESR2 1 READY ([0-9a-f]{8}) (0|10|100|1000) 2462000000 20000000 10\n"
)
END = re.compile(
    rb"@ESR2 1 END ([0-9a-f]{8}) ([A-Z_]{2,32}) (\d{1,9}) (\d{1,6}) (\d{1,8}) (\d{1,6})\n"
)


class LinkDeclined(ValueError):
    """No STSTART was sent and a fresh matching MINFO confirmed idle IQ."""


def check_options(peer, seconds, order):
    if (
        not isinstance(peer, str)
        or not re.fullmatch("[0-9a-f]{12}", peer)
        or int(peer[:2], 16) & 1
        or not int(peer, 16)
        or type(seconds) is not int
        or not 1 <= seconds <= 10
        or order not in ("IQ", "QI")
    ):
        raise ValueError("需要直连网卡的单播 MAC、1–10 整秒和明确的分量顺序")
    return seconds * RATE // PAIRS * PAIRS


def _send(port, line):
    command = (line + "\n").encode("ascii")
    if port.write(command) != len(command):
        raise OSError("S31 串口命令未完整发出")


def _identity(port, expected):
    _send(port, "MINFO")
    if (
        ModeInfo.parse(port.readline(257)) != expected
        or expected.running != "iq"
        or not expected.idle
        or expected.state != "valid"
        or not expected.other_elf
    ):
        raise ValueError("S31 启动标识、应用或镜像不符")


def _ready(port, expected, allowed):
    _identity(port, expected)
    # CSI -> IQ restarts the PHY. The PC can still be rebuilding its receive
    # path after the board reports gigabit link. Check for 2 s of stable
    # link before binding UDP and use only the last STINFO challenge.
    stable = 0
    for _ in range(40):
        if not allowed():
            raise PermissionError("已撤销长流实验授权")
        _send(port, "STINFO")
        reply = READY.fullmatch(port.readline(129))
        if not reply or int(reply[2]) not in (0, 1000):
            raise ValueError("S31 持续流档位、串口回执或千兆网口未就绪")
        stable = stable + 1 if int(reply[2]) == 1000 else 0
        if stable >= 11:
            return reply[1].decode()
        time.sleep(0.2)
    raise TimeoutError("S31 千兆直连握手超时")


class _BoundedStream(StreamArchive):
    fixed_packet_window = True


def _receive_timeout(sock):
    """Never enter a blocking receive without a confirmed native deadline."""
    if sys.platform == "win32" and isinstance(sock, socket.socket):
        try:
            # Windows accepts an integer millisecond timeout. The Python
            # timeout path otherwise polls readiness before *every* recv().
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVTIMEO, 50)
            if sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVTIMEO) == 50:
                sock.setblocking(True)
                return "winsock_rcvtimeo"
        except (OSError, AttributeError):
            pass
    sock.settimeout(0.05)
    return "python_timeout"


def _terminal(line, nonce, target):
    match = END.fullmatch(line)
    if not match or match[1].decode() != nonce:
        raise ValueError("S31 终止回执缺失或实例错误")
    status = match[2].decode()
    if status not in TERMINAL_STATUSES:
        raise ValueError("S31 未确认停止")
    produced, sent, us, backlog = [int(v) for v in match.groups()[2:]]
    if produced > target or produced % PAIRS or sent * PAIRS > produced:
        raise ValueError("S31 结束计数不一致")
    if status == "OK" and (
        produced != target
        or sent * PAIRS != target
        or backlog >= 7
        or abs(us - target // 20) > 100000
    ):
        raise ValueError("S31 采样窗口、硬件计数或结束时间异常")
    return {
        "status": status,
        "produced": produced,
        "sent": sent,
        "elapsed_us": us,
        "backlog": backlog,
    }


def _drain(port, nonce, target, pipe, allowed, stop_once, evidence):
    start = time.monotonic()
    keep = start + 0.4
    until = start + target / RATE + 1
    stopping = False
    while time.monotonic() < until:
        now = time.monotonic()
        if not stopping and (
            not allowed()
            or pipe.fault.is_set()
            or now - (pipe.last_packet or start) > 1
        ):
            pipe.errors["stop"] = "已撤销授权、接收中断或 1 秒未落入有效数据"
            stop_once()
            stopping = True
            until = now + 1
        elif not stopping and now >= keep:
            _send(port, "STKEEP " + nonce)
            keep = now + 0.4
        line = port.readline(129)
        if not line:
            continue
        if line.startswith((b"@", b"ERR ")):
            # A stale or malformed protocol reply is never eligible for retry.
            return _terminal(line, nonce, target)
        # UART0 is shared with IDF diagnostics. On unsolicited output stop
        # immediately, but allow a bounded tail for the matching END. Do not
        # persist private serial text or infer a reset from a log signature.
        event = evidence.setdefault(
            "unexpected_uart",
            {
                "first_us": int((time.monotonic() - start) * 1_000_000),
                "reads": 0,
                "bytes": 0,
                "task_wdt_text": False,
                "watchdog_trigger_text": False,
                "idle_timeout_mask": 0,
                "sender_on_cpu0": False,
                "capture_on_cpu1": False,
            },
        )
        event["reads"] += 1
        event["bytes"] += len(line)
        event["task_wdt_text"] |= b"task_wdt" in line
        # IDF reports the offending idle tasks separately from the tasks
        # running at the interrupt. Keep only known signatures, never the log.
        if b"task_wdt:" in line:
            event["watchdog_trigger_text"] |= b"Task watchdog got triggered." in line
            for core in (0, 1):
                if f" - IDLE{core} (CPU {core})".encode() in line:
                    event["idle_timeout_mask"] |= 1 << core
            event["sender_on_cpu0"] |= b"CPU 0: st_net" in line
            event["capture_on_cpu1"] |= b"CPU 1: snapshot" in line
        pipe.errors["control"] = "S31 串口出现非预期输出，采集已中止"
        if not stopping:
            pipe.errors["stop"] = "串口异常，已请求停止"
            stop_once()
            stopping = True
            until = time.monotonic() + 1
        if event["reads"] >= 16:
            raise ValueError("S31 串口非预期输出过多，缺少有效终止回执")
    raise TimeoutError("S31 终止回执超时")


def capture(
    port,
    expected,
    directory,
    *,
    peer,
    seconds,
    order,
    allowed,
    socket_factory=socket.socket,
):
    """Single trial. Stop on lease loss, stale data, any ambiguity or host backpressure."""
    target = check_options(peer, seconds, order)
    if not allowed():
        raise PermissionError("无长流实验授权")
    with socket_factory(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        port.timeout = 0.25
        port.write_timeout = 0.25
        try:
            nonce = _ready(port, expected, allowed)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER)
            sock.bind((LOCAL, PORT))
            sock.connect((BOARD, PORT))  # Kernel source filter. No datagrams are sent.
            wait = _receive_timeout(sock)
            archive = _BoundedStream(
                directory, int(nonce, 16), max_bytes=2 * target, order=order
            )
        except (ValueError, OSError) as exc:
            _identity(port, expected)
            raise LinkDeclined(str(exc)) from exc
        pipe = _Pipeline(
            sock, BOARD, archive, connected=True, requested_buffer=SOCKET_BUFFER
        )
        pipe.stats["receive_wait"] = wait
        evidence = {
            "device": asdict(expected),
            "seconds": seconds,
            "target": target,
            "stop_requested": False,
            "stop_confirmed": False,
            "host": pipe.stats,
            "faults": pipe.errors,
            "protocol": "S31-ESR2-UART/1",
        }
        requested = False
        expected_end = None

        def stop_once():
            # Even a short write can have reached the board. Never retry a
            # stop after a failed write or an ambiguous terminal response.
            if not evidence["stop_requested"]:
                evidence["stop_requested"] = True
                _send(port, "STSTOP " + nonce)

        try:
            pipe.writer.start()
            pipe.receiver.start()
            if pipe.fault.is_set() or not allowed():
                raise PermissionError("S31 长流启动前撤销")
            pipe.note_start()
            requested = True
            _send(port, f"STSTART {nonce} {peer} {seconds}")
            if port.readline(129) != f"@ESR2 1 START {nonce} {target}\n".encode():
                raise ValueError("S31 启动回执或样本数不符")
            port.timeout = 0.05
            end = _drain(port, nonce, target, pipe, allowed, stop_once, evidence)
            evidence.update(stop_confirmed=True, terminal=end)
            if end["status"] == "OK":
                expected_end = target
            else:
                pipe.errors["device"] = "板端停止 · " + end["status"]
            # UART END can precede draining the OS receive buffer. A fixed
            # grace interval used to discard a known tail on slow hosts.
            pipe.drain(3.0)
        except BaseException as exc:
            pipe.errors["control"] = str(exc) or type(exc).__name__
            raise
        finally:
            if requested and not evidence["stop_confirmed"]:
                try:
                    stop_once()
                    reason = "未确认板端停止"
                except Exception:  # noqa: BLE001 - still flush the archive on serial failure
                    reason = "串口不可用，未确认板端停止"
                prior = pipe.errors.get("stop")
                pipe.errors["stop"] = f"{prior} · {reason}" if prior else reason
            pipe.close()
            archive.finish(
                expected_end=expected_end,
                error=" / ".join(pipe.errors.values()),
                evidence=evidence,
            )
        _identity(port, expected)
        return archive.report
