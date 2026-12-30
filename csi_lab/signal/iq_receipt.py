"""IQ8 snapshot receipts shared by the offline verifier and wired transports."""

import hashlib
import re
import zlib


def _uint(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", value):
        raise ValueError("IQ8 回执数值无效")
    return int(value)


def _c5(fields: list[str]) -> dict:
    # Both chain revisions have the same prefix and trailer. The newer firmware
    # inserts staging diagnostics before "status". ESP_OK alone is insufficient.
    if (
        len(fields) < 23
        or fields[2] != "step"
        or fields[4] != "ready"
        or fields[7] != "dma"
        or fields[9] != "stop"
        or fields[11] != "cycles"
        or fields[13:19] != ["missing", "0", "check", "1", "signature", "1"]
        or fields[-4:-1] != ["status", "ESP_OK", "crc"]
        or any(
            fields.count(k) != 1
            for k in ("missing", "check", "signature", "status", "crc")
        )
    ):
        raise ValueError("C5 采集连续性、签名或状态检查失败")
    # Firmware can stop a sample after the requested payload.
    if _uint(fields[10]) < _uint(fields[1]):
        raise ValueError("C5 停止位置早于请求末尾")
    return {
        "board": "C5",
        "crc32": fields[-1].lower(),
        "missing": 0,
        "check": 1,
        "signature": 1,
        "status": "ESP_OK",
    }


def _s31(fields: list[str], rate_hz: int) -> dict:
    if len(fields) != 7:
        raise ValueError("S31 DATA 回执字段不完整")
    nodes, backlog, elapsed_us, clock_pairs = map(_uint, fields[3:])
    # Receiving a DATA header means firmware accepted the DMA sequence and FIFO.
    # Its timed span excludes the first node and includes the entire final node.
    count = _uint(fields[1])
    if not (
        2 <= nodes <= count
        and 1 <= backlog < 7
        and 0 < clock_pairs
        and abs(clock_pairs - count) <= 2048
    ):
        raise ValueError("S31 DMA 节点、积压或计时跨度无效")
    expected_us = clock_pairs * 1_000_000 / rate_hz
    if not elapsed_us or abs(elapsed_us - expected_us) > 40 + expected_us * 0.0001:
        raise ValueError("S31 DMA 计时不符")
    return {
        "board": "S31",
        "crc32": fields[2].lower(),
        "nodes": nodes,
        "backlog": backlog,
        "elapsed_us": elapsed_us,
        "clock_pairs": clock_pairs,
    }


def parse_receipt(receipt: str, expected_pairs: int, rate_hz: int) -> dict:
    """Validate the single firmware reply *before* waiting for a binary payload."""
    if (
        type(expected_pairs) is not int
        or expected_pairs <= 0
        or type(rate_hz) is not int
        or rate_hz <= 0
    ):
        raise ValueError("IQ8 样本对数和采样率必须是正整数")
    if (
        not isinstance(receipt, str)
        or len(receipt) > 2048
        or not receipt.isascii()
        or len(receipt.splitlines()) != 1
    ):
        raise ValueError("IQ8 回执格式无效")
    fields = receipt.split()
    if len(fields) < 2 or fields[0] not in ("IQ8CHAIN", "DATA"):
        raise ValueError("没有收到 IQ8 成功回执")
    if _uint(fields[1]) != expected_pairs:
        raise ValueError("IQ8 回执与请求样本对数不符")
    result = _c5(fields) if fields[0] == "IQ8CHAIN" else _s31(fields, rate_hz)
    if not re.fullmatch(r"[0-9a-f]{8}", result["crc32"]):
        raise ValueError("IQ8 回执 CRC32 格式无效")
    return {**result, "sample_count": expected_pairs, "rate_hz": rate_hz}


def verify_capture(raw: bytes, receipt: str, expected_pairs: int, rate_hz: int) -> dict:
    """Check a complete short capture. A diagnostic-only reply cannot pass."""
    result = parse_receipt(receipt, expected_pairs, rate_hz)
    if len(raw) != expected_pairs * 2:
        raise ValueError("IQ8 字节数与请求样本对数不符")
    if f"{zlib.crc32(raw):08x}" != result["crc32"]:
        raise ValueError("IQ8 原始载荷 CRC32 校验失败")
    return {**result, "sha256": hashlib.sha256(raw).hexdigest()}
