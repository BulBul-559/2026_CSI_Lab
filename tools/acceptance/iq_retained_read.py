"""Read a frozen C5 bench snapshot once under an existing exclusive UART lease.

The owner binds the trusted application pair, reservation, physical path and
guard generation. This module never arms, transmits RF, releases or restores.
A recovered copy cannot upgrade the original trial, even after a UART fault.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from csi_lab.hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    Endpoint,
    check_window,
    receiver_models,
)
from csi_lab.hardware.iq_blocks import HEADER, BlockAssembler, EndReceipt, Segment
from csi_lab.signal.iq_receipt import parse_receipt, verify_capture

from .iq_anchor import diagnostic_flags, fingerprint, save
from .iq_report import _application, _transition
from .iq_retained import _exchange, _identity, _mode

_SIZE = 2 * PAIRS
_BLOCK = 4096
_RETRIES = 2
_SCOPE = "frozen-c5-diagnostic-copy-only"


def _binding(receiver, report):
    """Accept a failed first transfer, never a failed board capture."""
    try:
        info = _identity(receiver)
        mac = info.mac
        plan, trial = report["plan"], report["round"]
        n, run = trial["round_no"], report["run_id"]
        rx, tx = plan["rx"], plan["tx"]
        item = trial["receivers"][mac]
        switch, before = report["switch"][mac], report["before"][mac]
        image = {"mac": mac, "csi_elf": info.other_elf, "iq_elf": info.running_elf}
        if not (
            diagnostic_flags(plan).get("retained_bench") is True
            and receiver_models(plan)[rx.index(mac)] == "C5"
            and len({tx, *rx}) == 1 + len(rx)
            and plan.get("anchor_pairs", PAIRS) == PAIRS
            and plan["rate_hz"] == RATE
            and plan["center_hz"] == 2462000000
            and plan["delay_us"] == DELAY_US
            and trial["plan_hash"] == fingerprint(plan)
            and re.fullmatch("[0-9a-f]{32}", run)
            and trial["run_id"] == run
            and report["restored"] is False
            and report["recovery_deferred"] is True
            and not report.get("retention", {}).get(mac, {}).get("released")
            and info.idle is True
            and _application(image, before, "csi")
            and _transition(image, switch, before, "iq") == asdict(info)
            and set(trial["members"]) == {tx, *rx}
            and trial["members"][tx] == report["before"][tx]["boot"]
            and all(
                trial["members"][m] == report["switch"][m]["observed"]["boot"]
                for m in rx
            )
            and set(trial["receivers"]) == set(rx)
            and type(n) is int
            and 1 <= n <= 2147483647
            and trial["sent"] is True
            and not trial.get("stop_unconfirmed")
            and item["anchor"] is True
            and item.get("board", "C5") == item.get("model", "C5") == "C5"
            and type(item["verified"]) is bool
            and all(
                type(item[k]) is int
                for k in ("rx_ctrl_us", "callback_us", "proxy_us", "proxy_delay_us")
            )
            and 0 <= item["rx_ctrl_us"] < 2**32
            and 0 <= item["callback_us"] < item["proxy_us"] < 2**63
            and item["proxy_delay_us"] == item["proxy_us"] - item["callback_us"]
        ):
            raise ValueError
        receipt = item["receipt"]
        check_window(receipt, PAIRS, "C5")
        crc = parse_receipt(receipt, PAIRS, RATE)["crc32"]
        if item.get("crc32", crc) != crc:
            raise ValueError
        return Segment(
            session=fingerprint(report),
            run=run,
            round_id=str(n),
            item=trial["plan_hash"],
            segment=crc,
            device=mac,
            boot=info.boot,
            generation=1,
            size=_SIZE,
            payload=_BLOCK,
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise ValueError("冻结段与原轮次、接收板或采样回执不符") from None


def _probe(receiver, segment, check):
    identity = f"{segment.boot} {segment.round_id}"
    crc = segment.segment
    check()
    _mode(receiver, idle=False)
    check()
    reply = _exchange(receiver, f"IHOLD {identity}")
    check()
    for state, drained in (("DRAINED", 1), ("PARTIAL", 0)):
        if reply == f"@IHOLD 1 {identity} {state} {_SIZE} {crc} {crc} {drained}":
            return {
                "schema_version": 1,
                "source_sha256": segment.session,
                "boot": segment.boot,
                "round_no": int(segment.round_id),
                "state": state,
                "bytes": _SIZE,
                "crc32": crc,
                "segment_tag": segment.tag.hex(),
            }
    raise ValueError("冻结段状态、长度或原始及当前 CRC32 不符")


def probe(receiver: Endpoint, report: dict) -> dict:
    """Read only MINFO and IHOLD. No IQ payload or transport details returned."""
    segment = _binding(receiver, report)
    result = _probe(receiver, segment, lambda: None)
    if fingerprint(report) != segment.session:
        raise ValueError("预检期间原记录发生变化")
    return result


def _frame(receiver, segment, offset, check):
    index = offset // _BLOCK
    length = segment.length(offset)
    check()
    try:
        receiver.send(
            f"IHGET {segment.boot} {segment.round_id} {segment.segment} {segment.tag.hex()} {index}"
        )
    except OSError:
        # A short or uncertain command write must not start another command.
        raise OSError("冻结段块请求未完整写入") from None
    frame = bytearray()
    deadline = monotonic() + 0.75
    for size in (HEADER.size, HEADER.size + length):
        while len(frame) < size:
            check()
            try:
                piece = receiver.wire.read(size - len(frame))
            except TimeoutError:
                piece = b""
            except OSError:
                raise OSError("读取冻结段时串口断开") from None
            if len(piece) > size - len(frame):
                raise ValueError("冻结段响应超长")
            frame.extend(piece)
            if size == HEADER.size and not frame.startswith(b"IQB1"[: len(frame)]):
                raise ValueError("冻结段请求被拒绝或非 IQB1 响应")
            if not piece or monotonic() >= deadline:
                raise TimeoutError("未收到完整 IQB1 块")
        if size == HEADER.size:
            _, tag, number, pos, n, _ = HEADER.unpack(frame)
            if (tag, number, pos, n) != (segment.tag, index, offset, length):
                raise ValueError("IQB1 响应与请求块不一致")
    check()
    return bytes(frame)


def _write_json(path, document):
    save(path, json.dumps(document, allow_nan=False, indent=2).encode())


def recover(
    receiver: Endpoint, report: dict, dest: Path, *, allowed: Callable[[], bool]
) -> dict:
    """Read one immutable segment into a new directory. Leave the cache pinned."""
    segment = _binding(receiver, report)
    end = EndReceipt(segment.tag, _SIZE, int(segment.segment, 16))
    dest = Path(dest)
    assembler = BlockAssembler(segment)
    retries = []
    prior = None
    deadline = monotonic() + 20

    def check():
        # Do not let an authorization timeout enter the block retry loop.
        try:
            current = allowed()
        except (OSError, ValueError, RuntimeError):
            raise PermissionError("无法确认冻结段读取授权") from None
        if current is not True or monotonic() >= deadline:
            raise PermissionError("冻结段读取授权已结束")

    def request(offsets):
        nonlocal prior
        (offset,) = offsets
        if prior == offset:
            retries.append(offset // _BLOCK)
        prior = offset
        yield _frame(receiver, segment, offset, check)

    check()
    dest.mkdir(mode=0o700, exist_ok=False)
    stage = "before"
    try:
        before = _probe(receiver, segment, check)
        if fingerprint(report) != segment.session:
            raise ValueError("读取前原记录发生变化")
        stage = "blocks"
        assembler.pull(request, window=1, retries=_RETRIES)
        stage = "after"
        after = _probe(receiver, segment, check)
        if before != after or fingerprint(report) != segment.session:
            raise ValueError("读取期间冻结段状态或原记录发生变化")
        stage = "verify"
        raw = assembler.verified(end)
        item = report["round"]["receivers"][segment.device]
        proof = verify_capture(raw, item["receipt"], PAIRS, RATE)
        # A first-transfer .partial is not a digest of the board snapshot.
        if item.get("sha256", proof["sha256"]) != proof["sha256"] or (
            item["verified"]
            and (
                item.get("payload_sha256") != proof["sha256"]
                or item.get("bytes") != _SIZE
            )
        ):
            raise ValueError("冻结段与原已验证摘要不一致")
        stage = "persist"
        target = dest / "retained.iq8"
        saved = assembler.save(target, end)
        if saved.sha256 != proof["sha256"]:
            raise OSError("冻结段复读摘要不符")
        evidence = {
            **before,
            **proof,
            "scope": _SCOPE,
            "released": False,
            "file": target.name,
            "receipt": item["receipt"],
            "original_verified": item["verified"],
            "blocks": segment.count,
            "block_bytes": _BLOCK,
            "retries": len(retries),
            "retried_indices": retries,
            "damaged_blocks": assembler.damaged,
            "before": before,
            "after": after,
        }
        _write_json(dest / "evidence.json", evidence)
        return evidence
    except (ValueError, OSError, RuntimeError):
        # Only a CRC-checked prefix. The whole segment may still be untrusted.
        prefix = assembler.received_prefix()
        if prefix:
            save(dest / "partial.iq8", prefix)
        _write_json(
            dest / "failure.json",
            {
                "scope": _SCOPE,
                "released": False,
                "source_sha256": segment.session,
                "stage": stage,
                "retried_indices": retries,
                "confirmed_prefix_bytes": len(prefix),
                "prefix_sha256": hashlib.sha256(prefix).hexdigest(),
            },
        )
        raise
