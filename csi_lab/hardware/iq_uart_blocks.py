"""Single S31 PSRAM snapshot, stop-and-wait IQB1 over a leased UART.

No automatic REC fallback, no re-trigger and no re-open on ambiguous state.
"""

import re
import secrets
import time
from pathlib import Path

from ..signal.iq_receipt import parse_receipt
from .iq_blocks import HEADER, BlockAssembler, EndReceipt, Segment
from .iq_mode import ModeInfo
from .iq_wired import reserve_input_buffer

PAIRS = 8_257_536
SIZE = 2 * PAIRS
BLOCK = 16_384
COUNT = SIZE // BLOCK
RATE = 20_000_000
CENTER = 2_462_000_000
PROFILE = "s31-iq8-20m-8257536"
SHORT_PAIRS = 179_456
SHORT_PROFILE = "s31-iq8-20m-179456"
PROFILES = {PAIRS: PROFILE, SHORT_PAIRS: SHORT_PROFILE}


def block_count(pairs):
    if type(pairs) is not int or pairs not in PROFILES:
        raise ValueError("IQB1 仅支持 S31 的两个固定长度")
    return (2 * pairs + BLOCK - 1) // BLOCK


def _write(port, command):
    data = (command + "\n").encode("ascii")
    if port.write(data) != len(data):
        raise OSError("IQB1 串口写入中断")


def _reply(port, command, timeout=1.0):
    port.timeout = timeout
    _write(port, command)
    data = port.readline(257)
    if not re.fullmatch(rb"[ -~]{1,255}\n", data):
        raise ValueError("IQB1 回执不完整")
    text = data[:-1].decode("ascii")
    if text.startswith(("ERR ", "@ERR ")):
        raise ValueError("IQB1 板端拒绝 · " + text)
    return text


def _check(port, expected):
    current = ModeInfo.parse((_reply(port, "MINFO") + "\n").encode("ascii"))
    if (
        current != expected
        or current.running != "iq"
        or current.state != "valid"
        or not current.idle
        or not current.other_elf
    ):
        raise ValueError("IQB1 应用、启动标识或身份不符")


def _download(port, segment, reader, check, evidence):
    name = segment.tag.hex()
    last = None

    def request(offsets):
        nonlocal last
        check()
        (offset,) = offsets
        index = offset // BLOCK
        if offset == last:
            evidence["retries"] += 1
            if len(evidence["retry_indices"]) < 64:
                evidence["retry_indices"].append(index)
            port.reset_input_buffer()
        last = offset
        port.timeout = 0.42
        _write(port, f"QBGET {name} {index:04d}")
        # The last block of the 179456-pair capture is 14848 B. Never wait
        # for padding or accept a full-size tail from a different capture.
        size = segment.length(offset) + HEADER.size
        frame = port.read(size)
        check()
        if len(frame) != size:
            evidence["short_reads"] += 1
            if frame.startswith((b"ERR ", b"@ERR ")):
                raise ValueError("IQB1 缓存已释放或命令被拒绝")
            raise TimeoutError("IQB1 单块截断")
        if HEADER.unpack_from(frame)[2] != index:
            raise ValueError("IQB1 回包序号与请求不符")
        yield frame

    try:
        reader.pull(request, window=1, retries=2)
    finally:
        evidence["confirmed_bytes"] = reader.confirmed
        evidence["crc_errors"] = reader.damaged


def prepare(
    port, expected, check, evidence, *, run, round_id, item, segment_id, pairs=PAIRS
):
    """Verify an already leased board and bind a fresh challenge to this segment."""
    count = block_count(pairs)
    check()
    reserve_input_buffer(port)
    port.write_timeout = 0.4
    _check(port, expected)
    check()
    capacity = re.fullmatch(
        r"S31SNAP 2462000000 20000000 (\d{1,10})", _reply(port, "INFO")
    )
    if not capacity or int(capacity[1]) < pairs:
        raise ValueError("S31 当前频率、采样率或 PSRAM 容量不符")
    check()
    ready = re.fullmatch(
        rf"@IQB1 READY ([0-9a-f]{{8}}) {pairs} {BLOCK} {count} 12000 180000",
        _reply(port, "QBINFO" if pairs == PAIRS else f"QBINFO {pairs}"),
    )
    if not ready:
        raise ValueError("需要 S31 IQB1 有线分块实验镜像")
    session = secrets.token_hex(16)
    segment = Segment(
        session,
        run,
        round_id,
        item,
        segment_id,
        expected.mac,
        expected.boot,
        int(ready[1], 16) + 1,
        2 * pairs,
        BLOCK,
    )
    name = segment.tag.hex()
    reader = BlockAssembler(segment)
    evidence.update(
        profile=PROFILES[pairs],
        tag=name,
        session=session,
        challenge=ready[1],
        mac=expected.mac,
        boot=expected.boot,
        iq_elf=expected.running_elf,
        block_size=BLOCK,
        block_count=count,
        retries=0,
        short_reads=0,
        retry_indices=[],
        verified=False,
        released=False,
        abandoned=False,
    )
    return reader


def download(port, reader, check, evidence):
    """Trigger once. Only read requests for a damaged frozen block may repeat."""
    segment = reader.segment
    pairs = segment.size // 2
    if (
        evidence.get("trigger_requested")
        or segment.payload != BLOCK
        or block_count(pairs) != segment.count
        or evidence["block_count"] != segment.count
        or evidence["block_size"] != BLOCK
        or evidence["session"] != segment.session
        or evidence["mac"] != segment.device
        or evidence["boot"] != segment.boot
        or evidence["profile"] != PROFILES[pairs]
        or evidence["tag"] != segment.tag.hex()
        or evidence["challenge"] != f"{segment.generation - 1:08x}"
    ):
        raise ValueError("IQB1 请求重复或与预检不符")
    check()
    started = time.monotonic()
    name = reader.segment.tag.hex()
    evidence["trigger_requested"] = True
    line = _reply(port, f"QBCAP {evidence['challenge']} {name}", timeout=5)
    prefix = f"@IQB1 HELD {name} "
    if not line.startswith(prefix + "DATA "):
        raise ValueError("IQB1 段标识或缓存回执不符")
    receipt = line[len(prefix) :]
    evidence["receipt"] = receipt
    evidence["header_ms"] = (time.monotonic() - started) * 1000
    info = parse_receipt(receipt, pairs, RATE)
    evidence["crc32"] = info["crc32"]
    end = EndReceipt(segment.tag, segment.size, int(info["crc32"], 16))
    _download(port, reader.segment, reader, check, evidence)
    check()
    return end


def release(port, expected, check, evidence):
    """Called only by the owner after a verified durable copy exists."""
    if evidence.get("release_requested") or evidence.get("verified") is not True:
        raise ValueError("IQB1 未完成校验或已请求释放")
    check()
    name, crc = evidence["tag"], evidence["crc32"]
    evidence["release_requested"] = True
    reply = _reply(port, f"QBSAVE {name} {crc}")
    if reply != f"@IQB1 SAVED {name} {crc}":
        raise ValueError("IQB1 未确认缓存释放")
    evidence["released"] = True
    check()
    _check(port, expected)
    evidence["identity_confirmed"] = True


def capture(
    port,
    expected: ModeInfo,
    path: Path,
    *,
    allowed,
    evidence: dict,
    pairs=PAIRS,
    legacy_abandon=False,
):
    """Return only after whole-segment CRC, persisted SHA-256 and board release."""
    start = time.monotonic()
    release_by = None

    def check():
        if not allowed() or time.monotonic() - start >= 170:
            raise PermissionError("IQB1 授权到期或已取消")
        if release_by is not None and time.monotonic() >= release_by:
            raise PermissionError("IQB1 持久化超出缓存空闲期限，未确认释放")

    block_count(pairs)
    if path.exists() or not path.parent.is_dir():
        raise FileExistsError("IQB1 输出目录不存在或文件已占用")
    reader = prepare(
        port,
        expected,
        check,
        evidence,
        run="s31-bench",
        round_id="1",
        item=PROFILES[pairs],
        segment_id="snapshot",
        pairs=pairs,
    )
    name = reader.segment.tag.hex()
    check()
    started = time.monotonic()
    try:
        end = download(port, reader, check, evidence)
        release_by = time.monotonic() + 11
        saved = reader.save(path, end)
        evidence.update(verified=True, sha256=saved.sha256, file=path.name)
        release(port, expected, check, evidence)
    except BaseException:
        if legacy_abandon and pairs == PAIRS and not evidence["released"]:
            try:
                check()
                port.reset_input_buffer()
                ack = _reply(port, f"QBQUIT {name}")
                evidence["abandoned"] = evidence["released"] = (
                    ack == f"@IQB1 ABANDONED {name}"
                )
            except (ValueError, OSError):
                pass
        raise
    finally:
        evidence["elapsed_ms"] = (time.monotonic() - started) * 1000
    return evidence
