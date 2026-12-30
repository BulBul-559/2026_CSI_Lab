"""Temporary single-receiver IQ listening under an existing exclusive lease.

Only local, explicitly qualified image/profile pairs can run. The caller owns
authorization and persistence. Resuming the iterator acknowledges the preceding
segment. IQB1 also requires the archive's digest before releasing the cache.
Abandoning a segment before acknowledgement never initiates another switch.
"""

import hashlib
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path
from threading import Event, Lock
from time import monotonic, monotonic_ns
from typing import Literal

from pydantic import Field

from . import iq_capture_blocks as blocks
from . import iq_capture_remote as remote
from .hardware import iq_uart_blocks as iqb1
from .hardware.iq_mode import ModeError, ModeInfo, ModeTarget, ModeTransaction
from .hardware.iq_wired import WiredIQ, select_profile
from .http import Body
from .iq_local import LocalModes, speed
from .iq_modes import ModeService
from .signal.iq import snapshot_quality


class ApprovedProfile(Body):
    physical_id: str = Field(pattern="^[a-f0-9]{12}$")
    profile: Literal["c5-iq8-20m-179456", "s31-iq8-20m-179456", "s31-iq8-20m-8257536"]
    iq_elf: str = Field(pattern="^[a-f0-9]{64}$")
    center_hz: int = Field(gt=0)
    order: Literal["IQ", "QI"]
    order_verified: bool = False
    silence_verified: bool = False
    readout: Literal["standard", "iqb1", "iqw1"] = "standard"

    @property
    def wire(self):
        return (
            self.profile + "-uart4m" if self.profile.startswith("c5-") else self.profile
        )


class ApprovalList(Body):
    schema_version: Literal[1]
    profiles: list[ApprovedProfile] = Field(min_length=1, max_length=192)


class CaptureError(RuntimeError):
    def __init__(self, message, *, raw=b"", meta=None):
        super().__init__(message)
        self.raw = raw
        self.meta = meta or {}


class CaptureStopped(CaptureError):
    """No further trigger and no in-flight window to isolate."""


class _Guard:
    """Re-evaluate consent at the serial write after the last MINFO check."""

    def __init__(self, serial, allowed, stop, owns_lease):
        self.serial = serial
        # WiredIQ requests the Win32 RX queue through this wrapper before
        # probing. Preserve the optional driver hook without exposing raw I/O.
        self.set_buffer_size = getattr(serial, "set_buffer_size", None)
        self.allowed = allowed
        self.stop = stop
        self.trigger_attempted = False
        self.trigger_ns = None
        self.owns_lease = owns_lease

    def write(self, data):
        # After a graceful stop only a read-only post-drain identity check is
        # safe. This is needed to finish an already started window and restore.
        verify = self.trigger_attempted and data == b"MINFO\n"
        if self.stop.is_set() or not (self.allowed() or (verify and self.owns_lease())):
            raise InterruptedError("IQ 授权已失效或已停止")
        if data.startswith((b"IQ8CHAINLONG ", b"REC ")):
            # A failed write may still have reached the physical board.
            self.trigger_attempted = True
            self.trigger_ns = monotonic_ns()
        return self.serial.write(data)

    def read(self, size):
        if self.stop.is_set():
            raise InterruptedError("IQ 回读已停止")
        return self.serial.read(size)

    def read_until(self, *args):
        if self.stop.is_set():
            raise InterruptedError("IQ 接收已停止")
        return self.serial.read_until(*args)

    def close(self):
        self.serial.close()


class CaptureAdapter:
    """One batch per lease. The adapter never discovers or enrolls a new board."""

    def __init__(
        self,
        modes: ModeService,
        approved: Iterable[ApprovedProfile],
        *,
        authorized: Callable[[], bool],
        owns_lease: Callable[[], bool] | None = None,
        recording: bool = False,
    ):
        self.modes = modes
        self.local = modes.transport
        self.authorized = authorized
        self.owns_lease = owns_lease or authorized
        self._lock = Lock()
        self._generation = 0
        self._profiles = {}
        if not isinstance(self.local, LocalModes):
            raise TypeError("IQ 监听需要已登记的本机双应用串口")
        seen = set()
        for p in approved:
            b = self.local.boards.get(p.physical_id)
            if p.readout == "iqw1":
                b = remote.validate(self.local, p)
            if p.readout == "iqb1":
                blocks.validate(b, p)
            elif p.iq_elf == blocks.DUAL_IQ_ELF:
                raise ValueError("S31 双长度镜像必须显式登记 IQB1 归档，禁止回退为 REC")
            wire = select_profile(p.wire, p.center_hz)
            key = p.physical_id, p.profile, p.center_hz
            if not b or b.iq_elf != p.iq_elf or b.model != wire.board or key in seen:
                raise ValueError("IQ 监听白名单与设备、应用或候选档位不符")
            seen.add(key)
            if p.readout in ("iqb1", "iqw1") and not recording:
                # Unplanned observation has no durable owner for cache release.
                continue
            self._profiles[key] = p

    def choices(self):
        """Show only enrolled and qualified receiver settings without opening a port."""
        return [
            (p.physical_id, p.profile, p.center_hz) for p in self._profiles.values()
        ]

    def route(self, mac, name, center_hz):
        p = self._profiles.get((mac, name, center_hz))
        if p is None:
            return None
        return "wireless" if p.readout == "iqw1" else "wired"

    def bridge_mac(self, mac):
        leaf = self.local.leaves.get(mac)
        return leaf.via if leaf else None

    def _inspect(self, mac, name, center_hz, *, refresh=False, allowed=None):
        p = self._profiles.get((mac, name, center_hz))
        if not p:
            raise CaptureError("此设备或采样档位未经有线实测，不可启动")
        wire = select_profile(p.wire, p.center_hz)
        binding = self.modes.binding({"physical_id": mac, "model": wire.board})
        if not binding or binding.iq_elf != p.iq_elf:
            raise CaptureError("IQ 应用登记已变化或服务停止")
        if binding.bridge and not binding.alternative_path:
            raise CaptureError("唯一桥接设备不能用于临时监听")
        extra = {}
        if p.readout == "iqb1":
            board = self.local.boards.get(mac)
            blocks.validate(board, p)
            if binding.csi_elf != board.csi_elf or binding.bridge or binding.via:
                raise CaptureError("IQB1 双应用登记或独立有线接法已变化")
            extra = {
                "readout": "iqb1",
                "experimental": True,
                "csi_elf": binding.csi_elf,
            }
        try:
            if p.readout == "iqw1":
                leaf = remote.validate(self.local, p)
                if binding.via != leaf.via or binding.csi_elf != leaf.csi_elf:
                    raise CaptureError("IQW1 无线绑定已改变")
                info = ModeInfo.parse(
                    self.local.guarded_exchange(
                        mac,
                        b"MINFO\n",
                        2.0,
                        allowed or (lambda: True),
                        refresh_bridge=refresh,
                    )
                )
                if info.running != "csi":
                    raise CaptureError(
                        "IQW1 仅允许从空闲 CSI 启动，请先核对是否有待恢复的缓存"
                    )
                extra = dict(
                    remote.ELFS,
                    readout="iqw1",
                    experimental=True,
                    bridge_mac=leaf.via,
                    bridge_boot_id=self.local.observed[leaf.via].boot,
                )
            else:
                info = ModeInfo.parse(self.local.exchange(mac, b"MINFO\n", 1.0))
        except (OSError, ModeError) as exc:
            raise CaptureError(str(exc)) from exc
        target = ModeTarget(
            mac,
            info.boot,
            "iq",
            binding.csi_elf,
            binding.iq_elf,
            binding.bridge,
            binding.alternative_path,
        )
        original = info.running
        other = "csi" if original == "iq" else "iq"
        if (
            info.mac != mac
            or info.state != "valid"
            or not info.idle
            or info.running_elf != target.elf(original)
            or info.other_elf != target.elf(other)
        ):
            raise CaptureError("IQ 板卡、双应用摘要或空闲状态不符")
        return (
            {
                "physical_id": mac,
                "profile": name,
                "boot_id": info.boot,
                "application": original,
                "board": wire.board,
                "sample_count": wire.pairs,
                "sample_rate_hz": wire.rate_hz,
                "center_hz": wire.center_hz,
                "order": p.order,
                "order_verified": p.order_verified,
                "silence_verified": p.silence_verified,
                "iq_elf": p.iq_elf,
                **extra,
            },
            target,
            p,
        )

    def preflight(self, device: dict, profile: dict, center_hz: int) -> dict:
        """One read-only check. Never switch, tune, or capture."""
        mac = device.get("physical_id")
        p = self._profiles.get((mac, profile.get("id"), center_hz))
        if p is None:
            raise CaptureError("此设备或采样档位未经有线实测，不可启动")
        wire = select_profile(p.wire, p.center_hz)
        if (
            center_hz != wire.center_hz
            or device.get("model") != wire.board
            or profile.get("model") != wire.board
            or profile.get("format") != "iq8"
            or profile.get("sample_count") != wire.pairs
            or profile.get("sample_rate_hz") != wire.rate_hz
            or center_hz not in profile.get("center_hz", [])
        ):
            raise CaptureError("监听配置不属于已验档位")
        if not self._lock.acquire(blocking=False):
            raise CaptureError("IQ 设备正在执行批次")
        try:
            return self._inspect(mac, p.profile, center_hz, refresh=True)[0]
        finally:
            self._lock.release()

    def _read(self, p, info, allowed, stop, meta):
        board = self.local.boards[p.physical_id]
        guard = None

        def opener(port, baud):
            nonlocal guard
            guard = _Guard(self.local.open(port, baud), allowed, stop, self.owns_lease)
            return guard

        with self.local.lock:
            try:
                port = self.local.resolve(board)
            except (OSError, ModeError) as exc:
                meta.update(
                    verified=False,
                    trigger_requested=False,
                    bytes_received=0,
                    recovery="isolated",
                )
                raise CaptureError(str(exc), meta=meta) from exc
            rx = WiredIQ(
                port,
                board.serial,
                p.wire,
                center_hz=p.center_hz,
                mac=board.mac,
                iq_elf=board.iq_elf,
                opener=opener,
                ports=self.local.ports,
            )
            try:
                with rx:
                    if rx.probe()["boot"] != info.boot:
                        raise CaptureError("IQ 启动实例已改变")
                    rx.prepare()
                    rx.arm()
                    rx.capture()
                    raw = rx.drain()
            except (OSError, ValueError, RuntimeError) as exc:
                status = rx.status()
                meta.update(
                    receipt=status.get("receipt"),
                    verified=False,
                    trigger_requested=guard is not None and guard.trigger_attempted,
                    bytes_received=status["bytes_received"],
                    recovery="isolated",
                )
                raise CaptureError(str(exc), raw=rx.received(), meta=meta) from exc
        status = rx.status()
        meta.update(
            {
                k: status[k]
                for k in (
                    "receipt",
                    "trigger_requested",
                    "crc32",
                    "sha256",
                    "bytes_received",
                    "host_request_to_header_ms",
                    "host_drain_ms",
                    "verified",
                )
            }
        )
        meta["host_trigger_ns"] = guard.trigger_ns
        meta["quality"] = snapshot_quality(raw, meta["sample_rate_hz"], p.order)
        return raw, meta

    def _read_blocks(self, info, allowed, meta, journal):
        """Hold UART and frozen segment until durable installation is acknowledged."""
        board = self.local.boards[info.mac]
        evidence = journal.begin(meta["round"])
        meta["segment_id"] = evidence["segment_id"]
        started = monotonic()
        reader = None
        delivered = False
        release_by = None

        def check():
            if not allowed() or monotonic() - started >= 170:
                raise PermissionError("IQB1 授权失效、已停止或回读超时")
            if release_by is not None and monotonic() >= release_by:
                raise PermissionError("IQB1 归档超出缓存空闲期限，未确认释放")

        try:
            with (
                self.local.lock,
                closing(
                    self.local.open(self.local.resolve(board), speed(board.model, "iq"))
                ) as port,
            ):
                reader = iqb1.prepare(
                    port,
                    info,
                    check,
                    evidence,
                    run=journal.run_id,
                    round_id=str(meta["round"]),
                    item=journal.item_id,
                    segment_id=meta["segment_id"],
                    pairs=meta["sample_count"],
                )
                meta["segment_tag"] = evidence["tag"]
                if journal.reserve is not None:
                    journal.reserve(meta, journal.receipts)
                if not self.owns_lease():
                    raise PermissionError("IQB1 设备租约失效，未触发采集")
                before = monotonic()
                end = iqb1.download(port, reader, check, evidence)
                # READY promises a 12 s idle limit. Leave a margin for the
                # final read and driver latency instead of sending a stale ACK.
                release_by = monotonic() + 11
                raw = reader.verified(end)
                sha = hashlib.sha256(raw).hexdigest()
                evidence.update(verified=True, sha256=sha)
                meta.update(
                    verified=True,
                    trigger_requested=True,
                    bytes_received=len(raw),
                    receipt=evidence["receipt"],
                    crc32=evidence["crc32"],
                    sha256=sha,
                    host_request_to_header_ms=evidence["header_ms"],
                    host_drain_ms=(monotonic() - before) * 1000 - evidence["header_ms"],
                )
                delivered = True
                yield raw, meta
                journal.require_saved(reader, sha)
                if not self.owns_lease():
                    raise PermissionError("IQB1 设备租约失效，未确认释放")
                iqb1.release(port, info, check, evidence)
                return meta
        except (OSError, ValueError, RuntimeError) as exc:
            # An uncertain trigger or release is never resolved by resetting,
            # abandoning the snapshot, or running another REC/QBCAP.
            partial = reader.received_prefix() if reader and not delivered else b""
            meta.update(
                recovery="isolated",
                trigger_requested=bool(evidence.get("trigger_requested")),
                receipt=evidence.get("receipt"),
                verified=False,
                bytes_received=evidence.get("confirmed_bytes", 0),
            )
            raise CaptureError(
                f"IQB1 回读或释放未确认，请核对板卡状态。{exc}", raw=partial, meta=meta
            ) from exc
        finally:
            evidence["elapsed_ms"] = (monotonic() - started) * 1000

    def batch(self, preflight: dict, stop: Event, rounds: int, *, journal=None):
        if type(rounds) is not int or not 1 <= rounds <= 10000:
            raise ValueError("IQ 轮次数无效")
        if not self._lock.acquire(blocking=False):
            raise CaptureError("IQ 监听正在执行")
        try:
            yield from self._run(preflight, stop, rounds, journal)
        finally:
            self._lock.release()

    def _run(self, preflight, stop, rounds, journal):
        restoring = False

        def allowed():
            if self.modes.stopping.is_set():
                return False
            if restoring:
                return self.owns_lease()
            return not stop.is_set() and self.authorized()

        if not allowed():
            raise CaptureError("IQ 监听未经授权或已停止")
        mac = preflight["physical_id"]
        current, target, p = self._inspect(
            mac, preflight["profile"], preflight["center_hz"], allowed=allowed
        )
        if current != preflight:
            raise CaptureError("预检以来设备状态或档位已改变")
        if p.readout == "iqw1" and (
            rounds != 1
            or not isinstance(journal, blocks.BlockJournal)
            or not callable(journal.reserve)
            or journal.receipts
        ):
            raise CaptureError("IQW1 仅支持具备持久归档的单站单次监听")
        if p.readout == "iqb1" and (
            not isinstance(journal, blocks.BlockJournal) or journal.receipts
        ):
            raise CaptureError("IQB1 仅支持具备持久归档的独立有线录制")
        self._generation += 1
        txn = ModeTransaction(
            self.local, generation=self._generation, authorized=allowed
        )
        result = txn.switch([target])[mac]
        if not result.success:
            raise CaptureError(
                result.error or "IQ 切换失败", meta={"switch": result.status}
            )
        original = result.original.running
        meta = {
            **current,
            "original_application": original,
            "original_boot_id": result.original.boot,
            "application": "iq",
            "boot_id": result.observed.boot,
            "switch": result.status,
            "recovery": "not_needed" if original == "iq" else "pending",
        }
        delivered = None
        completed = 0
        for index in range(rounds):
            if not allowed():
                break
            segment = {**meta, "round": index + 1}
            if p.readout == "iqw1":
                if (
                    result.status != "confirmed"
                    or result.original.boot != preflight["boot_id"]
                    or result.observed.boot == result.original.boot
                ):
                    raise CaptureError(
                        "IQW1 未确认新启动的接收板",
                        meta={**meta, "recovery": "isolated"},
                    )
                delivered = yield from remote.capture(
                    self.local,
                    result.observed,
                    lambda: allowed() and self.owns_lease(),
                    segment,
                    journal,
                    CaptureError,
                )
            elif p.readout == "iqb1":
                delivered = yield from self._read_blocks(
                    result.observed, allowed, segment, journal
                )
            else:
                raw, delivered = self._read(p, result.observed, allowed, stop, segment)
                yield raw, delivered
            completed += 1
        # Only normally resumed yields reach here. A partial read, CRC failure,
        # unknown switch result, or consumer closing early preserves the IQ state.
        restoring = True
        if original != "iq":
            if not allowed():
                raise CaptureError(
                    "设备租约失效，未自动切回", meta={**meta, "recovery": "isolated"}
                )
            recovery = txn.restore()[mac]
            if not recovery.success:
                raise CaptureError(
                    recovery.error or "原应用恢复失败",
                    meta={**meta, "recovery": recovery.status},
                )
            meta.update(
                recovery=recovery.status, restored_boot_id=recovery.observed.boot
            )
            if p.readout == "iqw1":
                if (
                    not allowed()
                    or recovery.status != "confirmed"
                    or recovery.observed.boot in (result.original.boot, meta["boot_id"])
                ):
                    raise CaptureError(
                        "IQW1 未确认恢复 CSI", meta={**meta, "recovery": "isolated"}
                    )
                remote.confirm(self.local, meta, recovery.observed, allowed)
        if completed != rounds:
            raise CaptureStopped("IQ 批次已停止", meta=meta)
        delivered["recovery"] = meta["recovery"]
        if "restored_boot_id" in meta:
            delivered["restored_boot_id"] = meta["restored_boot_id"]

    def capture(self, preflight: dict, stop: Event):
        """Single observation. Preserve verified bytes on a subsequent restore error."""
        result = None
        try:
            for result in self.batch(preflight, stop, 1):
                pass
        except CaptureError as exc:
            if result is not None:
                exc.raw = result[0]
                exc.meta = {**result[1], **exc.meta}
            raise
        return result


def local_adapter(
    modes: ModeService,
    path: Path | None,
    *,
    authorized,
    owns_lease=None,
    recording=False,
):
    if path is None:
        return None
    cfg = ApprovalList.model_validate_json(Path(path).read_bytes())
    return CaptureAdapter(
        modes,
        cfg.profiles,
        authorized=authorized,
        owns_lease=owns_lease,
        recording=recording,
    )
