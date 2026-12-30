"""One-shot wired IQ8 laboratory adapters. No network, boot switch or RF transmission.

Historical images do not attest the board MAC, expose timed arming, or
abort an in-flight DMA. The UART candidate also checks MAC, ELF and boot.
Bind the enumerated USB adapter and exact protocol,
consume one host authorization, and retain all bytes received on failure.
"""

import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace

from serial.tools import list_ports

from ..signal.iq_receipt import parse_receipt, verify_capture
from .serial_io import open_port


@dataclass(frozen=True)
class Profile:
    board: str
    center_hz: int
    pairs: int
    baud: int
    rate_hz: int = 20_000_000

    @property
    def name(self):
        suffix = "-uart4m" if self.baud == 4_000_000 else ""
        return f"{self.board.lower()}-iq8-20m-{self.pairs}{suffix}"


class C5Snapshot:
    """Native USB baseline or confirmed UART candidate. SYNC is only a nonce echo."""

    @staticmethod
    def probe(rx):
        challenge = f"SYNC {secrets.randbits(48)}"
        if rx.exchange(challenge) != challenge:
            raise ValueError("C5 SYNC 回显不符")
        info = rx.exchange("INFO")
        if not re.fullmatch(r"C5SDR 6 burst [1-9][0-9]*", info):
            raise ValueError("不是预期的 C5SDR 有线应用")
        return {"info": info}

    @staticmethod
    def prepare(rx):
        command = f"FREQ {rx.profile.center_hz // 1_000_000}"
        if rx.exchange(command) != "OK":
            raise ValueError("C5 未确认调谐")
        # Firmware acknowledges its configured frequency, not a calibrated LO.
        rx.evidence["tune_command"] = command

    @staticmethod
    def command(_profile):
        return "IQ8CHAINLONG 179456 1797 8576 7424"


class S31Snapshot:
    """UART0. Only REC N 1 requests the actual bytes. INFO capacity can change."""

    @staticmethod
    def probe(rx):
        info = rx.exchange("INFO")
        match = re.fullmatch(r"S31SNAP ([0-9]+) ([0-9]+) ([0-9]+)", info)
        if not match:
            raise ValueError("不是预期的 S31SNAP 有线应用")
        center, rate, capacity = map(int, match.groups())
        if center != rx.profile.center_hz or rate != rx.profile.rate_hz:
            raise ValueError("S31 频率或采样率与档位不符")
        if capacity < rx.profile.pairs:
            raise ValueError("S31 连续可用缓存不足")
        return {"info": info, "capacity_pairs": capacity}

    @staticmethod
    def prepare(rx):
        # This image has fixed tuning and reserves PSRAM only on REC.
        rx.evidence.update(S31Snapshot.probe(rx))

    @staticmethod
    def command(profile):
        return f"REC {profile.pairs} 1"


PROFILES = {
    item.name: item
    for item in (
        Profile("C5", 5_785_000_000, 179_456, 115_200),
        Profile("C5", 5_785_000_000, 179_456, 4_000_000),
        Profile("S31", 2_462_000_000, 179_456, 2_000_000),
        Profile("S31", 2_462_000_000, 8_257_536, 2_000_000),
    )
}


def select_profile(name, center_hz=None):
    """Resolve a bench setting, independent of Hub enrollment or qualification."""
    if name not in PROFILES:
        raise ValueError("未知 IQ 有线档位")
    base = PROFILES[name]
    if center_hz is None:
        return base
    allowed = (base.center_hz,)
    if base.board == "C5" and base.baud == 4_000_000:
        allowed += (2_412_000_000, 2_437_000_000, 2_462_000_000)
    if type(center_hz) is not int or center_hz not in allowed:
        raise ValueError("IQ 中心频率超出当前有线固件的接收档位")
    return replace(base, center_hz=center_hz)


def reserve_input_buffer(port):
    """A default 4 KiB Win32 receive queue holds only ~10 ms at 4 Mbaud."""
    configure = getattr(port, "set_buffer_size", None)
    if configure is not None:
        configure(rx_size=1024 * 1024)


class WiredIQ:
    """A single capture attempt, including its host-side evidence and partial bytes.

    The caller must own the device. Use one context per attempt. Abort stops
    host reads only. Do not reuse the port until in-flight output has settled.
    """

    def __init__(
        self,
        port,
        usb_serial,
        profile,
        *,
        mac=None,
        iq_elf=None,
        center_hz=None,
        opener=open_port,
        ports=list_ports.comports,
        clock=time.monotonic,
    ):
        if not port or not usb_serial or profile not in PROFILES:
            raise ValueError("须指定串口、USB 序列号和 IQ 档位")
        self.profile = select_profile(profile, center_hz)
        self._mac, self._elf = mac, iq_elf
        bound = self.profile.baud == 4_000_000 or mac is not None or iq_elf is not None
        if bound and (
            not re.fullmatch(r"[0-9a-f]{12}", mac or "")
            or not re.fullmatch(r"[0-9a-f]{64}", iq_elf or "")
        ):
            raise ValueError("候选 IQ 设备须绑定 MAC 和受信 IQ ELF 摘要")
        self.adapter = C5Snapshot if self.profile.board == "C5" else S31Snapshot
        self._port = port
        self._serial = usb_serial
        self._open = opener
        self._ports = ports
        self._clock = clock
        self._wire = None
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._data = bytearray()
        self._raw = None
        self._state = "new"
        self.evidence = {
            "profile": profile,
            "port": port,
            "usb_serial": usb_serial,
            "identity_source": "usb_adapter",
            "board": self.profile.board,
            "center_hz": self.profile.center_hz,
            "rate_hz": self.profile.rate_hz,
            "expected_pairs": self.profile.pairs,
            "trigger_requested": False,
            "verified": False,
            "released": False,
        }

    def _check(self, deadline=None):
        if self._cancel.is_set():
            raise InterruptedError("IQ 有线操作已取消")
        if deadline is not None and self._clock() >= deadline:
            raise TimeoutError("IQ 有线操作超时")

    def _identity(self):
        self._check()
        if [p.device for p in self._ports() if p.serial_number == self._serial] != [
            self._port
        ]:
            raise ValueError("USB 序列号或串口已变化，停止本次操作")

    def _confirm_image(self):
        if self._mac is None:
            return
        from .iq_mode import ModeInfo

        info = ModeInfo.parse((self.exchange("MINFO") + "\n").encode("ascii"))
        if (
            info.mac != self._mac
            or info.running != "iq"
            or info.running_elf != self._elf
            or info.state != "valid"
            or not info.idle
            or info.boot != self.evidence.get("boot", info.boot)
        ):
            raise ValueError("IQ 设备身份、启动实例、应用摘要或就绪状态不符")
        self.evidence.update(
            identity_source="MINFO",
            mac=info.mac,
            boot=info.boot,
            iq_elf=info.running_elf,
        )

    @contextmanager
    def _step(self, expected, target):
        with self._lock:
            if self.evidence["released"] or self._state != expected:
                raise RuntimeError(f"当前阶段 {self._state} 不允许进入 {target}")
            try:
                self._check()
                yield
                self._state = target
            except BaseException as error:
                self._state = "aborted" if self._cancel.is_set() else "failed"
                self.evidence["error"] = str(error) or type(error).__name__
                raise

    def exchange(self, command, *, deadline=None):
        self._check(deadline)
        line = (command + "\n").encode("ascii")
        if self._wire.write(line) != len(line):
            raise OSError("IQ 串口指令未完整写出")
        end = self._clock() + 5
        reply = bytearray()
        while not reply.endswith(b"\n"):
            self._check(end)
            reply.extend(self._wire.read_until(b"\n", 2049 - len(reply)))
            if len(reply) > 2048:
                raise ValueError("IQ 串口回执过长")
        self._check(end)
        text = reply.decode("ascii").rstrip("\r\n")
        self.evidence["last_reply"] = text
        if text.startswith("ERR"):
            raise ValueError(f"IQ 设备拒绝指令 · {text}")
        return text

    def probe(self):
        with self._step("new", "probed"):
            self._identity()
            self._wire = self._open(self._port, self.profile.baud)
            reserve_input_buffer(self._wire)
            self._identity()
            self._confirm_image()
            self.evidence.update(self.adapter.probe(self))
        return self.status()

    def prepare(self):
        with self._step("probed", "prepared"):
            self._identity()
            self.adapter.prepare(self)

    def arm(self):
        """A local five-second permit. The historical boards do not support timed arming."""
        with self._step("prepared", "armed"):
            self._identity()
            self._expires = self._clock() + 5

    def capture(self):
        with self._step("armed", "draining"):
            self._identity()
            self._check(self._expires)
            self._confirm_image()
            self._check(self._expires)
            self.evidence["trigger_requested"] = True
            start = self._clock()
            receipt = self.exchange(
                self.adapter.command(self.profile), deadline=self._expires
            )
            self._ready = self._clock()
            self.evidence["host_request_to_header_ms"] = (self._ready - start) * 1000
            self.evidence["receipt"] = receipt
            result = parse_receipt(receipt, self.profile.pairs, self.profile.rate_hz)
            if result["board"] != self.profile.board:
                raise ValueError("IQ 回执与接收型号不符")

    def drain(self) -> bytes:
        if self._raw is not None:
            return self._raw
        with self._step("draining", "complete"):
            size = self.profile.pairs * 2
            # Two line times plus five seconds for UART. Native USB is not baud limited.
            end = (
                self._ready
                + 5
                + (size * 20 / self.profile.baud if self.profile.board == "S31" else 0)
            )
            idle_deadline = self._clock() + 5
            while len(self._data) < size:
                self._check(min(end, idle_deadline))
                chunk = self._wire.read(min(65536, size - len(self._data)))
                self._data.extend(chunk)
                if chunk:
                    idle_deadline = self._clock() + 5
            self._check(end)
            self.evidence["host_drain_ms"] = (self._clock() - self._ready) * 1000
            raw = bytes(self._data)
            proof = verify_capture(
                raw, self.evidence["receipt"], self.profile.pairs, self.profile.rate_hz
            )
            self._identity()
            self._confirm_image()
            self.evidence.update(proof, verified=True)
            self._raw = raw
            self._data.clear()
        return self._raw

    def abort(self):
        self._cancel.set()

    def received(self) -> bytes:
        """Preserve a short read for diagnostics. This accessor does not claim completeness."""
        return self._raw if self._raw is not None else bytes(self._data)

    def status(self):
        return {
            **self.evidence,
            "stage": self._state,
            "cancel_requested": self._cancel.is_set(),
            "bytes_received": len(self._raw)
            if self._raw is not None
            else len(self._data),
        }

    def release(self):
        with self._lock:
            if not self.evidence["released"]:
                if self._wire is not None:
                    self._wire.close()
                self.evidence["released"] = True

    def __enter__(self):
        return self

    def __exit__(self, _kind, error, _traceback):
        try:
            self.release()
        except Exception as cleanup:
            self.evidence["cleanup_error"] = str(cleanup)
            if error is None:
                raise
