"""IQ8 replay. No acquisition, mutation of the archive, or client paths."""

import io
from typing import Literal
from zlib import crc32

from fastapi import APIRouter, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from .http import Problem, read, require

router = APIRouter(prefix="/iq")
MAX_BYTES = 2 * 8_257_536


def inspect(raw, order, rate_hz, center_hz, checksum, export):
    from .signal.iq import preview

    actual = f"{crc32(raw):08x}"
    require(
        not checksum or checksum.lower() == actual,
        422,
        "IQ_DIGEST_MISMATCH",
        "原始段 CRC32 与输入不符",
        actual=actual,
    )
    if export:
        from .signal.iq_h5 import write_capture

        target = io.BytesIO()
        write_capture(
            target,
            raw,
            rate_hz=rate_hz,
            center_hz=center_hz,
            order=order,
            metadata={
                "source": "offline",
                "order_verified": False,
                "quality": preview(raw, rate_hz, order)["quality"],
            },
        )
        return Response(
            target.getvalue(),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="iq-{actual}.h5"'},
        )
    try:
        result = preview(raw, rate_hz, order)
    except ValueError as exc:
        raise Problem(422, "IQ_BAD_INPUT", "无法解析该 IQ8 数据段") from exc
    return dict(
        result, center_hz=center_hz, order_verified=False, verified=bool(checksum)
    )


@router.post("/preview")
async def preview_iq(
    request: Request,
    order: Literal["IQ", "QI"],
    center_hz: int = Query(ge=1, le=10_000_000_000),
    rate_hz: int = Query(ge=1, le=100_000_000),
    checksum: str | None = Query(None, pattern="^[a-fA-F0-9]{8}$"),
    export: bool = False,
):
    with read(request):
        pass
    require(
        request.headers.get("content-type", "").split(";")[0]
        == "application/octet-stream",
        415,
        "IQ_FORMAT",
        "请选择无文件头的 IQ8 原始段",
    )
    size = request.headers.get("content-length", "")
    limit = (413, "IQ_TOO_LARGE", "单段最多 8,257,536 个复采样点")
    if size:
        require(size.isdecimal() and len(size) <= 10 and int(size) <= MAX_BYTES, *limit)
    # Bound total memory before receiving the body, even for chunked uploads.
    gate = request.app.state.iq_slots
    require(
        gate.acquire(blocking=False), 503, "IQ_BUSY", "正在处理其他 IQ 文件，请稍后重试"
    )
    try:
        buf = bytearray()
        async for part in request.stream():
            require(len(buf) + len(part) <= MAX_BYTES, *limit)
            buf.extend(part)
        require(
            len(buf) >= 2 and len(buf) % 2 == 0,
            422,
            "IQ_LENGTH",
            "IQ8 需要完整的双分量样本，请检查文件长度",
        )
        return await run_in_threadpool(
            inspect, bytes(buf), order, rate_hz, center_hz, checksum, export
        )
    finally:
        gate.release()
