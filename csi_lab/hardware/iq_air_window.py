"""IQB1 on the dedicated, authenticated C5 CH11 read-only bridge.

The bridge serializes received frames in ascending index order. A response is
one bounded binary record following a line. Missing radio frames are repairable.
A truncated serial record is terminal. Only the remote snapshot path can
re-request an unclosed window within the existing selective retry budget.
"""

import json
import math
import re
import zlib
from collections.abc import Callable
from time import monotonic, perf_counter_ns

from .iq_blocks import HEADER, BlockAssembler, CorruptedBlock, Segment

PAYLOAD = 160
WIDTH = 16
SIZE = 2 * 179456
_HEADER = re.compile(
    r"@IHWINDOW 1 ([0-9a-f]{32}) (0|[1-9][0-9]{0,3}) ([0-9a-f]{4}) "
    r"([0-9a-f]{4}) (0|[1-9][0-9]{0,3}) (OK|GAPS|NOEND)"
)


def _bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def _receive(read, length, check):
    stop = monotonic() + 0.6
    raw = bytearray()
    while len(raw) < length:
        check()
        part = read(length - len(raw))
        if not part or monotonic() >= stop or len(raw) + len(part) > length:
            raise TimeoutError("无线桥二进制回执截断或超时")
        raw.extend(part)
    check()
    return raw


def _one(segment, assembler, first, mask, query, read, check, evidence):
    check()
    log = evidence["windows"]
    timing = evidence["host_timing_us"]
    token = segment.tag.hex()
    key = f"{segment.boot} {segment.round_id} {segment.segment} {token}"
    start_ns = perf_counter_ns()
    try:
        line = query(f"IHWINDOW {key} {first} {mask:04x}")
    finally:
        # Includes bridge round trip and UART header. Not a radio latency.
        timing["request_to_header"] += (perf_counter_ns() - start_ns) // 1000
    header = _HEADER.fullmatch(line)
    if (
        not header
        or header[1] != token
        or int(header[2]) != first
        or int(header[3], 16) != mask
    ):
        raise ValueError("无线回执与段、起点或请求位图不符")
    received, size, status = int(header[4], 16), int(header[5]), header[6]
    if (
        received & ~mask
        or status == "OK"
        and received != mask
        or status == "GAPS"
        and received == mask
    ):
        raise ValueError("无线桥返回的块位图或终态无效")
    chunks = [
        (bit, HEADER.size + segment.length((first + bit) * PAYLOAD))
        for bit in _bits(received)
    ]
    if size != sum(n for _, n in chunks):
        raise ValueError("无线桥响应长度不符")
    log.append(
        {
            "first": first,
            "asked": mask,
            "received": received,
            "state": status,
            "valid": 0,
        }
    )
    start_ns = perf_counter_ns()
    try:
        raw = _receive(read, size, check)
    finally:
        timing["body_read"] += (perf_counter_ns() - start_ns) // 1000
    start, valid = 0, 0
    for bit, length in chunks:
        frame = bytes(raw[start : start + length])
        start += length
        if HEADER.unpack_from(frame)[2] != first + bit:
            raise ValueError("无线桥块号与位图不符")
        try:
            assembler.accept(frame)
        except CorruptedBlock:
            # Keep a bounded diagnostic even when the missing block is repaired.
            errors = evidence["crc_errors"]
            if len(errors) < WIDTH:
                prefix_crc = zlib.crc32(frame[: HEADER.size - 4])
                computed = zlib.crc32(frame[HEADER.size :], prefix_crc)
                errors.append(
                    {
                        "request": len(log) - 1,
                        "index": first + bit,
                        "reported": f"{HEADER.unpack_from(frame)[-1]:08x}",
                        "computed": f"{computed:08x}",
                    }
                )
            continue
        valid |= 1 << bit
        log[-1]["valid"] = valid
    # Keep actual CRC-valid bytes for diagnostics and strict comparison with
    # duplicates. Without an authenticated end, no bit is eligible for credit.
    return None if status == "NOEND" else valid


def download(
    segment: Segment,
    assembler: BlockAssembler,
    *,
    query: Callable[[str], str],
    read: Callable[[int], bytes],
    check: Callable[[], None],
    evidence: dict,
    retry_noend: bool = False,
):
    """Fill one empty snapshot. The owner must verify end CRC + persisted SHA."""
    if (
        segment.payload != PAYLOAD
        or segment.size != SIZE
        or segment != assembler.segment
        or assembler.confirmed
        or not re.fullmatch("[0-9a-f]{16}", segment.boot)
        or not re.fullmatch("[1-9][0-9]{0,9}", segment.round_id)
        or not re.fullmatch("[0-9a-f]{8}", segment.segment)
    ):
        raise ValueError("仅允许已冻结的 C5 长窗及本轮新建缓冲区")
    started = monotonic()
    log = []
    evidence.update(
        windows=log,
        payload_bytes=PAYLOAD,
        total_blocks=segment.count,
        extra_requests=0,
        repair_blocks=0,
        host_timing_us={"request_to_header": 0, "body_read": 0},
        crc_errors=[],
    )
    try:
        for first in range(0, segment.count, WIDTH):
            total = min(WIDTH, segment.count - first)
            missing = (1 << total) - 1
            for attempt, limit in enumerate((WIDTH, WIDTH // 2, WIDTH // 4, 1)):
                # Take a snapshot each pass. Every block is requested at most
                # once per pass; a hole cannot consume a later block's budget.
                pending = missing
                while pending:
                    mask = 0
                    for bit in _bits(pending):
                        mask |= 1 << bit
                        if mask.bit_count() == limit:
                            break
                    pending &= ~mask
                    if attempt:
                        evidence["extra_requests"] += 1
                        evidence["repair_blocks"] += mask.bit_count()
                    valid = _one(
                        segment, assembler, first, mask, query, read, check, evidence
                    )
                    if valid is None:
                        if retry_noend is not True:
                            raise TimeoutError("无线缓存未返回已认证的窗口结束回执")
                        # Leave every asked bit missing for the next, smaller
                        # pass. No inner retry or additional budget.
                        continue
                    missing &= ~valid
                if not missing:
                    break
            if missing:
                raise TimeoutError(
                    f"无线分块补读耗尽，首个缺块 {first + next(_bits(missing))}"
                )
        check()
    finally:
        evidence.update(
            confirmed_bytes=assembler.confirmed,
            damaged_blocks=assembler.damaged,
            duration_ms=round((monotonic() - started) * 1000, 3),
        )


def _need(test):
    if not test:
        raise ValueError("无线分窗记录不一致")


def _equal(left, right):
    _need(
        json.dumps(left, sort_keys=True, allow_nan=False)
        == json.dumps(right, sort_keys=True, allow_nan=False)
    )


def audit_windows(segment, result, *, limit_ms, retry_noend=False):
    # Check not only union coverage but the exact bounded retry schedule.
    # A later mask cannot silently reread already-accepted blocks.
    rows = result["windows"]
    _need(isinstance(rows, list) and result["blocks"] == [])
    duration = result["duration_ms"]
    _need(
        type(duration) in (float, int)
        and math.isfinite(duration)
        and 0 < duration < limit_ms
    )
    index = extra = repairs = damaged = gaps = unclosed = 0
    crc_failures = []
    for first in range(0, segment.count, WIDTH):
        missing = list(range(min(WIDTH, segment.count - first)))
        for limit in (WIDTH, 8, 4, 1):
            pending, missing = missing, []
            for begin in range(0, len(pending), limit):
                bits = pending[begin : begin + limit]
                asked = sum(1 << i for i in bits)
                row = rows[index]
                index += 1
                received, valid = row["received"], row["valid"]
                _need(
                    type(received) is int
                    and type(valid) is int
                    and not received & ~asked
                    and not valid & ~received
                )
                # A missing authenticated end invalidates the entire request.
                # Keep CRC-valid D frames as diagnostics, never as coverage.
                no_end = retry_noend and row["state"] == "NOEND"
                expected = "OK" if received == asked else "GAPS"
                _equal(
                    row,
                    {
                        "first": first,
                        "asked": asked,
                        "received": received,
                        "valid": valid,
                        "state": "NOEND" if no_end else expected,
                    },
                )
                if limit != WIDTH:
                    extra += 1
                    repairs += len(bits)
                damaged += (received ^ valid).bit_count()
                if len(crc_failures) < WIDTH:
                    crc_failures.extend(
                        (index - 1, first + bit)
                        for bit in bits
                        if (received ^ valid) & (1 << bit)
                    )
                gaps += (asked ^ received).bit_count()
                if no_end:
                    unclosed += 1
                    missing.extend(bits)
                else:
                    missing.extend(bit for bit in bits if not valid & (1 << bit))
            if not missing:
                break
        _need(not missing)
    _need(index == len(rows))
    values = {
        "payload_bytes": segment.payload,
        "total_blocks": segment.count,
        "extra_requests": extra,
        "repair_blocks": repairs,
        "confirmed_bytes": segment.size,
        "damaged_blocks": damaged,
    }
    _equal({k: result[k] for k in values}, values)
    # The original capture format predates the optional host diagnostics.
    if "host_timing_us" in result or "crc_errors" in result:
        timing = result["host_timing_us"]
        _need(
            isinstance(timing, dict)
            and set(timing) == {"request_to_header", "body_read"}
            and all(type(us) is int and us >= 0 for us in timing.values())
            and sum(timing.values()) <= round(duration * 1000) + 1
        )
        errors = result["crc_errors"]
        _need(isinstance(errors, list) and len(errors) == min(damaged, WIDTH))
        for failure, (request, block) in zip(errors, crc_failures[:WIDTH], strict=True):
            _equal([failure["request"], failure["index"]], [request, block])
            _need(
                all(
                    re.fullmatch("[0-9a-f]{8}", failure[k])
                    for k in ("reported", "computed")
                )
                and failure["reported"] != failure["computed"]
            )
        values["host_timing_us"] = timing
        values["first_crc_error_indices"] = [err["index"] for err in errors]
    if unclosed:
        values["missing_end_receipts"] = unclosed
    return dict(**values, missing_responses=gaps, duration_ms=duration, requests=index)
