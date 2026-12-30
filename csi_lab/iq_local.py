"""Explicit local UART enrollment for the dual-application development build.

No discovery or mode probes on unlisted ports. The trusted manifest is an
operator-provided file, never an HTTP parameter. Enrollment requires both
image identifiers and the permanent serial number of the actual bridge.
"""

import re
from contextlib import closing
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Literal

from pydantic import Field
from serial.tools import list_ports

from .hardware.iq_mode import ModeError, ModeInfo
from .hardware.port_guard import PortGuard
from .hardware.serial_io import open_port
from .http import Body
from .iq_modes import ModeService, WiredBinding


class Binding(Body):
    model: Literal["C5", "S31"]
    mac: str = Field(pattern="^[a-f0-9]{12}$")
    serial: str = Field(pattern="^[A-Za-z0-9_-]{4,80}$")
    csi_elf: str = Field(pattern="^[a-f0-9]{64}$")
    iq_elf: str = Field(pattern="^[a-f0-9]{64}$")
    bridge: bool = False
    iq_reset: Literal["software", "uart_rts"] = "software"


class WirelessLeaf(Body):
    """C5 behind a reserved CH11 bridge. Capture needs separate IQW1 approval."""

    model: Literal["C5"]
    mac: str = Field(pattern="^[a-f0-9]{12}$")
    via: str = Field(pattern="^[a-f0-9]{12}$")
    csi_elf: str = Field(pattern="^[a-f0-9]{64}$")
    iq_elf: str = Field(pattern="^[a-f0-9]{64}$")


class Enrollment(Body):
    schema_version: Literal[1]
    devices: list[Binding] = Field(min_length=1, max_length=64)
    wireless_controls: list[WirelessLeaf] = Field(default_factory=list, max_length=1)


def speed(model, application):
    if model == "C5":
        return 4_000_000
    return 921_600 if application == "csi" else 2_000_000


class LocalModes:
    def __init__(
        self, boards, *, ports=list_ports.comports, opener=open_port, leaves=()
    ):
        self.boards = {b.mac: b for b in boards}
        if len(self.boards) != len(boards) or len({b.serial for b in boards}) != len(
            boards
        ):
            raise ValueError("双应用控制板的物理 ID 和串口序列号必须唯一")
        self.lock = Lock()
        self.ports = ports
        self.open = opener
        self.observed = {}
        if any(b.iq_reset == "uart_rts" and b.model != "S31" for b in boards):
            raise ValueError("仅已验证的 S31 USB-UART 可用 RTS 切换 IQ")
        self.leaves = {b.mac: b for b in leaves}
        if len(self.leaves) != len(leaves) or any(
            b.mac in self.boards
            or b.via not in self.boards
            or not self.boards[b.via].bridge
            or b.iq_elf == b.csi_elf
            for b in leaves
        ):
            raise ValueError("无线节点需要独立物理身份和已保留的有线桥")
        self.routes = {}

    def _relay(self, leaf, request, deadline, authorized):
        # Called with the same interlock as local serial transactions. A new
        # bridge boot can only be adopted by another explicit operator probe.
        bridge = self.boards[leaf.via]
        current = self.observed.get(leaf.mac)
        if request != b"MINFO\n":
            match = re.fullmatch(
                rb"(MPREP|MCOMMIT|MCONFIRM|MABORT) [0-9a-f]{16} ([0-9a-f]{16})"
                rb"((?: (?:csi|iq) [0-9a-f]{64} [0-9]{4,5} [0-9]{1,10})?) ([0-9a-f]{12})\n",
                request,
            )
            if (
                not match
                or (match[1] == b"MPREP") != bool(match[3])
                or not current
                or (match[2] != current.boot.encode() or match[4] != leaf.mac.encode())
            ):
                raise ModeError("MODE_IDENTITY")

        def ask(port, line):
            if not authorized():
                raise ModeError("NOT_AUTHORIZED")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ModeError("MODE_TIMEOUT")
            port.write_timeout = remaining
            if port.write(line) != len(line):
                raise ModeError("MODE_PATH_LOST")
            port.timeout = max(0, deadline - monotonic())
            reply = port.readline(257)
            if not reply or not reply.endswith(b"\n") or len(reply) > 256:
                raise ModeError("MODE_PATH_LOST")
            return reply

        with closing(
            self.open(self.resolve(bridge), speed(bridge.model, "csi"))
        ) as port:
            info = ModeInfo.parse(ask(port, b"MINFO\n"))
            if (
                info.mac != bridge.mac
                or info.running != "csi"
                or info.state != "valid"
                or not info.idle
                or (info.running_elf, info.other_elf) != (bridge.csi_elf, bridge.iq_elf)
            ):
                raise ModeError("MODE_BRIDGE_UNAVAILABLE")
            if self.routes.get(leaf.mac, info.boot) != info.boot:
                raise ModeError("MODE_BRIDGE_CHANGED")
            self.routes[leaf.mac] = info.boot
            self.observed[bridge.mac] = info
            frame = f"WBR {info.boot} {leaf.mac} ".encode() + request
            if len(frame) > 192:
                raise ModeError("MODE_PROTOCOL")
            answer = ask(port, frame)
        prefix = f"@WBR {leaf.mac} ".encode()
        if answer.startswith(b"@WERR "):
            raise ModeError("MODE_PATH_LOST")
        if not answer.startswith(prefix):
            raise ModeError("MODE_WRONG_BOARD")
        reply = answer[len(prefix) :]
        if request == b"MINFO\n":
            observed = ModeInfo.parse(reply)
            if observed.mac != leaf.mac:
                raise ModeError("MODE_WRONG_BOARD")
            self.observed[leaf.mac] = observed
        return reply

    def resolve(self, board):
        matches = [
            p.device
            for p in self.ports()
            if p.serial_number == board.serial
            and (p.vid, p.pid)
            == ((0x1A86, 0x55D3) if board.model == "C5" else (0x10C4, 0xEA60))
        ]
        if len(matches) != 1:
            raise ModeError("MODE_PATH_LOST")
        return matches[0]

    def exchange(self, mac, request, timeout_s, *, refresh_bridge=False):
        return self.guarded_exchange(
            mac, request, timeout_s, lambda: True, refresh_bridge=refresh_bridge
        )

    def guarded_exchange(
        self, mac, request, timeout_s, authorized, *, refresh_bridge=False
    ):
        board = self.boards.get(mac)
        if (not board and mac not in self.leaves) or timeout_s <= 0:
            raise ModeError("MODE_UNSUPPORTED")
        deadline = monotonic() + timeout_s
        if not self.lock.acquire(timeout=timeout_s):
            raise ModeError("MODE_TIMEOUT")
        try:
            if mac in self.leaves:
                if refresh_bridge and request == b"MINFO\n":
                    self.routes.pop(mac, None)
                    self.observed.pop(mac, None)
                return self._relay(self.leaves[mac], request, deadline, authorized)
            current = self.observed.get(mac)
            order = [current.running if current else "csi"]
            if request == b"MINFO\n":
                order.append("iq" if order[0] == "csi" else "csi")
            else:
                args = request.split()
                if (
                    current is None
                    or len(args) < 4
                    or args[0] not in (b"MPREP", b"MCOMMIT", b"MCONFIRM", b"MABORT")
                    or args[2] != current.boot.encode()
                    or args[-1] != mac.encode()
                    or request.count(b"\n") != 1
                    or not request.endswith(b"\n")
                ):
                    raise ModeError("MODE_IDENTITY")
            rates = list(dict.fromkeys(speed(board.model, a) for a in order))
            for i, baud in enumerate(rates):
                port = self.resolve(board)
                with closing(self.open(port, baud)) as serial:
                    if not authorized():
                        raise ModeError("NOT_AUTHORIZED")
                    remaining = (deadline - monotonic()) / (len(rates) - i)
                    if remaining <= 0:
                        raise ModeError("MODE_TIMEOUT")
                    serial.write_timeout = remaining
                    serial.timeout = remaining
                    # S31 changes baud at reboot. End a possible partial line
                    # left by the previous rate before the read-only probe.
                    probe = request == b"MINFO\n" and board.model == "S31"
                    wire = b"\n" + request if probe else request
                    if serial.write(wire) != len(wire):
                        raise ModeError("MODE_PATH_LOST")
                    cutoff = monotonic() + remaining
                    for _ in range(4):
                        reply = serial.readline(257)
                        if not probe or not reply or reply.startswith(b"@MODE "):
                            break
                        serial.timeout = max(0, cutoff - monotonic())
                    # S31 may retain a PSRAM controller state across CPU resets.
                    # Pulse EN once inside the firmware's post-ACK reset grace
                    # period. Never reset on a probe, uncertain ACK or timeout.
                    if (
                        board.iq_reset == "uart_rts"
                        and current
                        and current.running == "csi"
                        and request.startswith(b"MCOMMIT ")
                        and reply.rstrip(b"\r\n") == b"@COMMIT " + request.split()[1]
                        and reply.endswith(b"\n")
                        and monotonic() + 0.18 < deadline
                    ):
                        try:
                            serial.rts = True
                            sleep(0.18)
                        finally:
                            serial.rts = False
                if request != b"MINFO\n":
                    return reply
                if not reply.startswith(b"@MODE "):
                    continue
                try:
                    info = ModeInfo.parse(reply)
                except ModeError as exc:
                    # A baud transition can truncate the first v1 status line.
                    # Only repeat read-only discovery, never a mode command.
                    if (
                        probe
                        and reply.startswith(b"@MODE 1 ")
                        and str(exc) in ("MODE_PROTOCOL", "MODE_UNSUPPORTED")
                    ):
                        continue
                    raise
                if info.mac != mac or speed(board.model, info.running) != baud:
                    raise ModeError("MODE_WRONG_BOARD")
                self.observed[mac] = info
                return reply
            raise ModeError("MODE_PATH_LOST")
        finally:
            self.lock.release()


def local_service(store, path: Path | None):
    if not path:
        return ModeService(store)
    cfg = Enrollment.model_validate_json(Path(path).read_bytes())
    local = LocalModes(cfg.devices, leaves=cfg.wireless_controls)
    if store is not None:
        local.lock = PortGuard(store.epoch)
        store.local_modes = local
    return ModeService(
        store,
        local,
        {
            b.mac: WiredBinding(b.model, b.csi_elf, b.iq_elf, b.bridge)
            for b in cfg.devices
        }
        | {
            b.mac: WiredBinding(b.model, b.csi_elf, b.iq_elf, via=b.via)
            for b in cfg.wireless_controls
        },
    )
