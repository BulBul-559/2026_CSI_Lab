"""Bounded wired CSI↔IQ transactions. No flashing, scanning or automatic recording.

The caller owns the session and physical devices, authorizes a specific set
of targets and supplies a trusted image pair. Reconnect only through the
authorized wired mapping. A lost commit ACK is resolved by MINFO alone.
"""

import re
from dataclasses import dataclass, replace
from math import isfinite
from secrets import token_hex
from threading import Lock
from time import monotonic, sleep
from typing import Protocol


class ModeError(RuntimeError):
    pass


class Transport(Protocol):
    def exchange(self, mac: str, request: bytes, timeout_s: float) -> bytes:
        """Exactly one command and one reply. Never retry a write."""
        ...


class WiredModeTransport:
    """An explicitly supplied serial lease may refresh the port after reboot.

    lease(mac, timeout_s) yields a binary port with bounded read/write
    timeouts and no reset on open. Enumeration belongs to the owner.
    """

    def __init__(self, lease):
        self.lease = lease

    def exchange(self, mac, request, timeout_s):
        return self.guarded_exchange(mac, request, timeout_s, lambda: True)

    def guarded_exchange(self, mac, request, timeout_s, authorized):
        with self.lease(mac, timeout_s) as port:
            if not authorized():
                raise ModeError("NOT_AUTHORIZED")
            if port.write(request) != len(request):
                raise OSError("short mode command write")
            return port.readline(257)


def _line(reply):
    if not reply:
        raise ModeError("MODE_PATH_LOST")
    if (
        not isinstance(reply, bytes)
        or len(reply) > 256
        or not re.fullmatch(rb"[ -~]+\r?\n", reply)
    ):
        raise ModeError("MODE_PROTOCOL")
    line = reply.rstrip(b"\r\n").decode("ascii")
    if re.fullmatch(r"@ERR [a-zA-Z0-9_\-]+", line):
        raise ModeError("DEVICE_" + line[5:])
    return line


@dataclass(frozen=True)
class ModeInfo:
    mac: str
    boot: str
    running: str
    running_elf: str
    other_elf: str | None
    state: str
    idle: bool
    last_op: str | None

    @classmethod
    def parse(cls, reply: bytes):
        match = re.fullmatch(
            r"@MODE 1 ([0-9a-f]{12}) ([0-9a-f]{16}) (csi|iq) ([0-9a-f]{64}) "
            r"([0-9a-f]{64}|-) (valid|pending|invalid) ([01]) ([0-9a-f]{16}|-)",
            _line(reply),
        )
        if not match:
            raise ModeError("MODE_UNSUPPORTED")
        mac, boot, app, running, other, state, idle, op = match.groups()
        return cls(
            mac,
            boot,
            app,
            running,
            None if other == "-" else other,
            state,
            idle == "1",
            None if op == "-" else op,
        )


@dataclass(frozen=True)
class ModeTarget:
    mac: str
    boot: str
    target: str
    csi_elf: str
    iq_elf: str
    bridge: bool = False
    alternative_path: bool = False

    def __post_init__(self):
        if (
            self.target not in ("csi", "iq")
            or self.csi_elf == self.iq_elf
            or not all(
                re.fullmatch(f"[0-9a-f]{{{n}}}", v)
                for v, n in [
                    (self.mac, 12),
                    (self.boot, 16),
                    (self.csi_elf, 64),
                    (self.iq_elf, 64),
                ]
            )
        ):
            raise ValueError("切换目标、物理身份或受信应用摘要无效")

    def elf(self, app):
        return self.csi_elf if app == "csi" else self.iq_elf


@dataclass
class ModeResult:
    target: ModeTarget
    op: str
    status: str = "planned"
    original: ModeInfo | None = None
    observed: ModeInfo | None = None
    error: str | None = None
    cleanup_error: str | None = None
    commit_ack: bool = False
    confirmation_ack: bool = False

    @property
    def success(self):
        return self.status in ("unchanged", "confirmed")


class ModeTransaction:
    """One group decision. Repeated calls return its original per-board result.

    Caller must include current lease, generation, user consent, cancellation
    and recovery-path checks in authorized(). Restore is a new operation and
    must only be requested once any captures on the group have been secured.
    """

    def __init__(
        self,
        transport: Transport,
        *,
        generation: int,
        authorized,
        ttl_ms=10000,
        timeout_s=30,
        clock=monotonic,
        wait=sleep,
    ):
        if not (
            type(generation) is int
            and 1 <= generation <= 2_147_483_647
            and type(ttl_ms) is int
            and 1000 <= ttl_ms <= 30000
            and 0 < timeout_s <= 120
            and isfinite(timeout_s)
            and callable(authorized)
        ):
            raise ValueError("代次、租约、等待时间或授权回调无效")
        self.transport = transport
        self.generation = generation
        self.authorized = authorized
        self.ttl_ms = ttl_ms
        self.timeout_s = timeout_s
        self.clock = clock
        self.wait = wait
        self.lock = Lock()
        self.results = {}
        self.recovery = None

    def _exchange(self, mac, line, deadline):
        if not self.authorized():
            raise ModeError("NOT_AUTHORIZED")
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise ModeError("MODE_TIMEOUT")
        try:
            # A reserved bridge collects two bounded radio replies per command.
            exchange_s = 2.0 if mac in getattr(self.transport, "leaves", {}) else 1.0
            request = (line + "\n").encode("ascii")
            timeout = min(remaining, exchange_s)
            guarded = getattr(self.transport, "guarded_exchange", None)
            if guarded is not None:
                # The port interlock, USB open or relay handshake can outlive
                # the lease checked above. Recheck at each physical write.
                def still_allowed():
                    return self.authorized() and self.clock() < deadline

                return guarded(mac, request, timeout, still_allowed)
            return self.transport.exchange(mac, request, timeout)
        except OSError as exc:
            raise ModeError("MODE_PATH_LOST") from exc

    def _info(self, entry, deadline):
        mac = entry.target.mac
        info = ModeInfo.parse(self._exchange(mac, "MINFO", deadline))
        if info.mac != mac:
            raise ModeError("MODE_WRONG_BOARD")
        entry.observed = info
        return info

    def _command(self, entry, action, deadline):
        t = entry.target
        op = entry.op
        boot = entry.observed.boot if action == "CONFIRM" else t.boot
        line = f"M{action} {op} {boot}"
        if action == "PREP":
            line += f" {t.target} {t.elf(t.target)} {self.ttl_ms} {self.generation}"
        msg = self._exchange(t.mac, line + " " + t.mac, deadline)
        if _line(msg) != f"@{action} {op}":
            raise ModeError("MODE_ACK_MISMATCH")

    def _preflight(self, entry):
        t = entry.target
        info = self._info(entry, self.clock() + self.timeout_s)
        entry.original = info
        if info.boot != t.boot:
            raise ModeError("MODE_BOOT_CHANGED")
        if not info.idle or info.state != "valid":
            raise ModeError("MODE_NOT_READY")
        if info.running_elf != t.elf(info.running):
            raise ModeError("MODE_IMAGE_MISMATCH")
        if info.running == t.target:
            entry.status = "unchanged"
        elif info.other_elf != t.elf(t.target):
            raise ModeError("MODE_IMAGE_MISMATCH")
        elif t.bridge and not t.alternative_path:
            raise ModeError("MODE_LAST_BRIDGE")
        else:
            entry.status = "checked"

    def _after_commit(self, entry):
        """Probe until a *different* boot answers. A pending image needs confirmation."""
        t = entry.target
        deadline = self.clock() + self.timeout_s
        confirmed_boot = None
        while self.clock() < deadline:
            try:
                info = self._info(entry, deadline)
            except ModeError as exc:
                # USB enumeration and the previous baud can exhaust one
                # probe while the board resets. Keep the overall deadline.
                if str(exc) not in ("MODE_PATH_LOST", "MODE_TIMEOUT"):
                    raise
                info = None
            if info is not None and info.boot != t.boot:
                if info.running != t.target:
                    if (
                        info.running_elf == entry.original.running_elf
                        and info.state == "valid"
                    ):
                        entry.status = "rolled_back"
                        raise ModeError("MODE_ROLLED_BACK")
                    raise ModeError("MODE_WRONG_APP")
                if (
                    info.running_elf != t.elf(t.target)
                    or info.other_elf != entry.original.running_elf
                    or info.last_op != entry.op
                    or not info.idle
                    or info.state == "invalid"
                    or (confirmed_boot and info.boot != confirmed_boot)
                ):
                    raise ModeError("MODE_VERIFY_FAILED")
                if info.state == "valid":
                    entry.status = "confirmed"
                    return
                if not confirmed_boot:
                    confirmed_boot = info.boot
                    try:
                        self._command(entry, "CONFIRM", deadline)
                        entry.confirmation_ack = True
                    except ModeError as exc:
                        if str(exc) not in (
                            "MODE_PATH_LOST",
                            "MODE_ACK_MISMATCH",
                            "MODE_PROTOCOL",
                        ):
                            raise
                    continue
            self.wait(min(0.1, max(0, deadline - self.clock())))
        raise ModeError("MODE_PATH_LOST")

    def _start(self, entries):
        deadlines = {}
        try:
            for current in entries:
                self._preflight(current)
            for current in entries:
                if current.status == "unchanged":
                    continue
                current.status = "preparing"
                deadlines[current.op] = self.clock() + self.ttl_ms / 1000
                self._command(current, "PREP", deadlines[current.op])
                current.status = "prepared"
            for current in entries:
                if current.status == "unchanged":
                    continue
                if self.clock() >= deadlines[current.op]:
                    raise ModeError("MODE_PREP_EXPIRED")
                current.status = "committing"
                try:
                    self._command(current, "COMMIT", deadlines[current.op])
                    current.commit_ack = True
                except ModeError as exc:
                    if str(exc) not in (
                        "MODE_PATH_LOST",
                        "MODE_ACK_MISMATCH",
                        "MODE_PROTOCOL",
                    ):
                        raise
                self._after_commit(current)
        except ModeError as exc:
            current.error = str(exc)
            if current.status == "preparing" and current.error.startswith("DEVICE_"):
                # An explicit PREP rejection created no reservation for this op.
                # Aborting it could instead produce STALE on an occupied board.
                current.status = "rejected"
            elif current.status == "committing":
                current.status = "isolated"
            for entry in entries:
                if entry.status in ("prepared", "preparing"):
                    try:
                        self._command(entry, "ABORT", self.clock() + self.timeout_s)
                        entry.status = "aborted"
                    except ModeError as cleanup:
                        entry.status = "isolated"
                        entry.cleanup_error = str(cleanup)
                elif entry.status in ("planned", "checked"):
                    entry.status = "blocked"

    def switch(self, targets):
        with self.lock:
            unique = {}
            for target in targets:
                if unique.setdefault(target.mac, target) != target:
                    raise ValueError("同一物理设备存在不一致的目标")
            if not unique:
                raise ValueError("请选择切换设备")
            if self.results:
                if unique != {k: v.target for k, v in self.results.items()}:
                    raise ModeError("MODE_OPERATION_CONFLICT")
                return self.results
            entries = [
                ModeResult(t, token_hex(8))
                for t in sorted(unique.values(), key=lambda t: t.bridge)
            ]
            self.results = {e.target.mac: e for e in entries}
            self._start(entries)
            if not all(e.success for e in entries):
                self._restore()
            return self.results

    def _restore(self):
        if self.recovery is None:
            self.recovery = {}
            for mac, entry in self.results.items():
                if entry.status != "confirmed":
                    continue
                original = replace(
                    entry.target,
                    boot=entry.observed.boot,
                    target=entry.original.running,
                )
                rollback = ModeResult(original, token_hex(8))
                self._start([rollback])
                self.recovery[mac] = rollback
        return self.recovery

    def restore(self):
        with self.lock:
            if not self.results:
                raise ModeError("MODE_NOT_STARTED")
            return self._restore()
