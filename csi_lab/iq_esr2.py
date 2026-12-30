"""Local, file-only S31 long-stream experiments. Never connects to a board."""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from anyio import fail_after
from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from .hardware.iq_stream import CENTER, HEADER, PACKET, RATE, StreamArchive
from .hardware.iq_stream_replay import SpoolReader, benchmark
from .http import Problem, identity, require

router = APIRouter(prefix="/iq/esr2")
MAX_REPORT = 256 * 1024
MAX_INDEX = 8 * 1024 * 1024
MAX_RAW = 600 * RATE * 2
MAX_PACKETS = 16 * 1024 * 1024


def _preview(reader):
    from .signal.iq import preview

    result = reader.finish()
    if reader.window:
        view = preview(bytes(reader.window), RATE, result["order"])
        result["preview"] = dict(view, center_hz=CENTER, verified=False)
    return result


def _packets(raw, order):
    magic, version, bits, epoch, rate, *_ = HEADER.unpack_from(raw)
    if (magic, version, bits, rate) != (b"ESR2", 2, 8, RATE):
        raise ValueError("ESR2 首包格式不符")
    with TemporaryDirectory() as base:
        folder = Path(base) / "esr2"
        writer = StreamArchive(folder, epoch, max_bytes=len(raw), order=order)
        try:
            for offset in range(0, len(raw), PACKET):
                writer.feed(raw[offset : offset + PACKET])
        finally:
            # A concatenation of received packets cannot prove when capture ended.
            writer.finish()
        with (folder / "index.jsonl").open("rb") as index:
            reader = SpoolReader(writer.report, index)
        with (folder / "samples.iq8").open("rb") as data:
            while chunk := data.read(1024 * 1024):
                reader.feed(chunk)
        result = _preview(reader)
        result["kind"] = "packets"
        return result


def _open_spool(metadata, split, raw_size):
    report = json.loads(metadata[:split])
    reader = SpoolReader(report, io.BytesIO(metadata[split:]), navigation=True)
    if reader.size != raw_size:
        raise ValueError("原始流长度与索引不符")
    return reader


async def _receive(request, size, kind, order, split, prefix_size):
    """Only metadata and the longest run's bounded preview are retained for spools."""
    buf = bytearray()
    received = 0
    reader = None
    async for chunk in request.stream():
        received += len(chunk)
        require(received <= size, 413, "ESR2_LIMIT", "文件超过声明长度")
        if kind != "spool":
            buf.extend(chunk)
            continue
        if reader is None:
            take = min(len(chunk), prefix_size - len(buf))
            buf.extend(chunk[:take])
            if len(buf) < prefix_size:
                continue
            reader = await run_in_threadpool(
                _open_spool, buf, split, size - prefix_size
            )
            buf.clear()
            chunk = memoryview(chunk)[take:]
        reader.feed(chunk)
    require(received == size, 422, "ESR2_LENGTH", "文件传输不完整")
    if kind == "report":
        return await run_in_threadpool(benchmark, buf)
    if kind == "packets":
        return await run_in_threadpool(_packets, bytes(buf), order)
    return await run_in_threadpool(_preview, reader)


@router.post("/replay")
async def replay(
    request: Request,
    kind: Literal["report", "packets", "spool"],
    order: Literal["IQ", "QI"] | None = None,
    status_bytes: int = Query(0, ge=0, le=MAX_REPORT),
    index_bytes: int = Query(0, ge=0, le=MAX_INDEX),
):
    """A spool is a Blob of status.json + index.jsonl + samples.iq8, in that order."""
    with request.app.state.store.transaction() as cx:
        identity(request, cx, admin=True, write=True)
    require(
        request.headers.get("content-type", "").split(";")[0]
        == "application/octet-stream",
        415,
        "ESR2_FORMAT",
        "请选择 ESR2 实验文件",
    )
    header = request.headers.get("content-length", "")
    require(
        header.isdecimal() and len(header) <= 12,
        411,
        "ESR2_LENGTH",
        "需要准确的文件长度",
    )
    size = int(header)
    prefix = status_bytes + index_bytes
    limit = {"report": MAX_REPORT, "packets": MAX_PACKETS, "spool": prefix + MAX_RAW}[
        kind
    ]
    require(size <= limit, 413, "ESR2_LIMIT", "ESR2 文件超出分析上限")
    require(
        size > 0
        and (
            (kind == "report" and not prefix and not order)
            or (kind == "packets" and not prefix and order and size % PACKET == 0)
            or (kind == "spool" and not order and status_bytes and size >= prefix)
        ),
        422,
        "ESR2_LENGTH",
        "请核对文件类型、长度和分量顺序",
    )
    gate = request.app.state.iq_slots
    require(
        gate.acquire(blocking=False), 503, "IQ_BUSY", "正在处理其他 IQ 文件，请稍后重试"
    )
    try:
        with fail_after(600 if kind == "spool" else 60):
            return await _receive(request, size, kind, order, status_bytes, prefix)
    except TimeoutError as exc:
        raise Problem(408, "ESR2_TIMEOUT", "读取超时，请在本机重新选择文件") from exc
    except (ValueError, OverflowError, RecursionError) as exc:
        raise Problem(
            422, "ESR2_INVALID", "ESR2 统计、索引、原始数据摘要或报文校验失败"
        ) from exc
    except OSError as exc:
        raise Problem(503, "ESR2_STORAGE", "报文暂存失败，请核查本机可用空间") from exc
    finally:
        gate.release()
