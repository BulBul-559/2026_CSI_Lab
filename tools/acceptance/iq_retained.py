"""C5 retained bench on an already leased wired Endpoint. No port discovery.

Use HostEndpoint for this receiver only in run_once. After _save_receivers,
verify is read-only on the board. Calling confirm_saved is the separate,
explicit decision to release this one snapshot. Keep the lease throughout.
"""

import os
import re
import stat
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event

from csi_lab.hardware.iq_anchor import PAIRS, RATE, Endpoint, check_window
from csi_lab.hardware.iq_mode import ModeError, ModeInfo
from csi_lab.signal.iq_receipt import verify_capture

_SIZE = 2 * PAIRS
_BLOCK = 4096


class ReleaseUncertain(RuntimeError):
    """The single release attempt was not fully confirmed. Do not replay it."""


def _identity(receiver):
    info = receiver.identity
    if (
        receiver.model != "C5"
        or not isinstance(info, ModeInfo)
        or info.running != "iq"
        or info.state != "valid"
        or not info.other_elf
        or info.running_elf == info.other_elf
        or not re.fullmatch("[0-9a-f]{12}", info.mac)
        or not re.fullmatch("[0-9a-f]{16}", info.boot)
    ):
        raise ValueError("需要已确认的 C5 IQ 实例")
    return info


def _exchange(receiver, command):
    try:
        receiver.send(command)
        return receiver.line(1.0)
    except (ValueError, RuntimeError, OSError):
        raise OSError("C5 缓存命令未收到有效应答") from None


def _mode(receiver, *, idle):
    expected = replace(_identity(receiver), idle=idle)
    line = _exchange(receiver, "MINFO")
    try:
        current = ModeInfo.parse(line.encode("ascii") + b"\n")
    except (ModeError, UnicodeError):
        raise ValueError("C5 缓存状态回执无效") from None
    if current != expected:
        raise ValueError("C5 启动实例、应用或缓存占用状态不符")


@dataclass(frozen=True)
class HostEndpoint(Endpoint):
    """Only this one-shot receiver changes from idle to held after IARM."""

    _armed: Event = field(default_factory=Event, init=False, repr=False, compare=False)

    def expect(self, app):
        if app != "iq" or not _identity(self).idle:
            raise ValueError("需要在空闲 IQ 实例上预约")
        _mode(self, idle=not self._armed.is_set())

    def request(self, line, expected):
        boot = _identity(self).boot
        arm = re.fullmatch(
            rf"IARM {boot} [0-9a-f]{{12}} ([1-9][0-9]{{0,9}}) [0-9a-f]{{64}} "
            r"[1-9][0-9]{3,5} [1-9][0-9]{3,4}",
            line,
        )
        if self._armed.is_set() or not arm or expected != f"IARMED {boot} {arm[1]}":
            raise ValueError("仅允许本次 C5 短窗预约")
        self._armed.set()
        super().request(line, expected)


def _readback(dest, mac):
    """Bound the read and flush the existing file without creating or truncating it."""
    path = Path(dest) / (mac + ".iq8")
    try:
        original = path.lstat()
        if not stat.S_ISREG(original.st_mode) or original.st_size != _SIZE:
            raise ValueError("C5 采样文件类型或长度不符")
        with path.open("r+b") as stream:
            if not os.path.samestat(original, os.fstat(stream.fileno())):
                raise ValueError("C5 采样文件已替换")
            os.fsync(stream.fileno())
            data = stream.read(_SIZE + 1)
        if not os.path.samestat(original, path.lstat()) or len(data) != _SIZE:
            raise ValueError("C5 采样文件已变更")
    except OSError:
        raise OSError("无法确认 C5 采样文件已落盘") from None
    return data


def _saved(receiver, dest, outcome):
    info = _identity(receiver)
    try:
        n = outcome["round_no"]
        item = outcome["receivers"][info.mac]
        if (
            type(n) is not int
            or not 1 <= n <= 2147483647
            or outcome["members"][info.mac] != info.boot
            or outcome["sent"] is not True
            or item["anchor"] is not True
            or item["verified"] is not True
            or item.get("model", "C5") != "C5"
            or item["file"] != info.mac + ".iq8"
            or type(item["bytes"]) is not int
            or item["bytes"] != _SIZE
            or any(key in item for key in ("raw", "error", "storage_error"))
        ):
            raise ValueError
        receipt = item["receipt"]
        check_window(receipt, PAIRS, "C5")
        data = _readback(dest, info.mac)
        evidence = verify_capture(data, receipt, PAIRS, RATE)
        if item["payload_sha256"] != evidence["sha256"] or any(
            type(item[k]) is not type(v) or item[k] != v for k, v in evidence.items()
        ):
            raise ValueError
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise ValueError("C5 轮次、回执或落盘证据不一致") from None
    return info, n, data, evidence


def _blocks(data):
    return [
        {
            "offset": offset,
            "bytes": _BLOCK,
            "crc32": f"{zlib.crc32(data[offset : offset + _BLOCK]):08x}",
        }
        for offset in (0, _SIZE - _BLOCK)
    ]


def release_record(boot, n, data, evidence, *, released):
    """Canonical fields for a verified immutable C5 snapshot."""
    return {
        "boot": boot,
        "round_no": n,
        "bytes": _SIZE,
        "crc32": evidence["crc32"],
        "sha256": evidence["sha256"],
        "blocks": _blocks(data),
        "released": released,
    }


def verify(receiver: Endpoint, dest: Path, outcome: dict) -> dict:
    """Compare original and recomputed full CRCs plus both endpoint ranges."""
    info, n, data, evidence = _saved(receiver, dest, outcome)
    identity = f"{info.boot} {n}"
    crc = evidence["crc32"]
    _mode(receiver, idle=False)
    held = _exchange(receiver, f"IHOLD {identity}")
    if held != f"@IHOLD 1 {identity} DRAINED {_SIZE} {crc} {crc} 1":
        raise ValueError("板端未排空或整段缓存校验不符")
    record = release_record(info.boot, n, data, evidence, released=False)
    for block in record["blocks"]:
        offset, checksum = block["offset"], block["crc32"]
        key = f"{identity} {offset} {_BLOCK}"
        if _exchange(receiver, f"IHCHECK {key}") != f"@IHCHECK 1 {key} {checksum}":
            raise ValueError("C5 首尾分块校验不符")
    return record


def confirm_saved(receiver: Endpoint, dest: Path, outcome: dict) -> dict:
    """Recheck under the same lease, send IHFREE SAVED once, then demand idle."""
    proof = verify(receiver, dest, outcome)
    # The file might have changed while waiting for the UART replies.
    info, n, _, evidence = _saved(receiver, dest, outcome)
    if (info.boot, n, evidence["sha256"]) != (
        proof["boot"],
        proof["round_no"],
        proof["sha256"],
    ):
        raise ValueError("C5 释放前证据已变更")
    key = f"{info.boot} {n} {proof['crc32']}"
    try:
        if _exchange(receiver, f"IHFREE {key} SAVED") != f"@IHFREE 1 {key} RELEASED":
            raise ValueError
        _mode(receiver, idle=True)
    except (ValueError, RuntimeError, OSError):
        raise ReleaseUncertain("C5 释放未确认，停止换槽并人工核对，禁止重发") from None
    return {**proof, "released": True}
