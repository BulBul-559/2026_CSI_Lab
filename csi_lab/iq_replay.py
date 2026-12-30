"""Opt-in, read-only replay of named local IQ H5 packages.

The operator selects files at Hub startup. Only a registered content digest
crosses the API as a selector, and the reader checks that digest again on the
bytes it actually parses. No device access, imports, archive writes or uploads.
"""

import re
from pathlib import Path

from fastapi import APIRouter, Request

from .http import Problem, read, require

router = APIRouter(prefix="/iq/replay")


def mounts(paths=()):
    registered = {}
    for source in paths:
        from .signal.iq_replay import file_digest

        path = Path(source).absolute()
        registered.setdefault(file_digest(path), path)
    return registered


@router.get("/files")
def list_files(request: Request):
    with read(request):
        return {
            "items": [
                {"sha256": key, "name": path.name}
                for key, path in request.app.state.iq_files.items()
            ]
        }


def _load(request, key, index=None, *, station=False):
    with read(request, admin=station):
        files = request.app.state.iq_files
        require(
            re.fullmatch("[0-9a-f]{64}", key) and key in files,
            404,
            "IQ_FILE_UNKNOWN",
            "未登记这个 IQ H5 文件",
        )
        path = files[key]
    gate = request.app.state.iq_slots
    require(
        gate.acquire(blocking=False), 503, "IQ_BUSY", "正在处理其他 IQ 文件，请稍后重试"
    )
    try:
        if station:
            from .iq_station_binding import inspect_file

            return inspect_file(path, key)

        from .signal import iq_replay

        if index is None:
            return iq_replay.describe(path, expected_sha256=key)
        return iq_replay.preview(path, index, expected_sha256=key)
    except (FileNotFoundError, PermissionError) as exc:
        raise Problem(
            404, "IQ_FILE_UNAVAILABLE", "已登记文件不可用，请检查 Hub 上的原文件"
        ) from exc
    except (OSError, ValueError) as exc:
        raise Problem(
            409,
            "IQ_REPLAY_INVALID",
            "文件已变化、数据段不存在或 IQ H5 校验未通过。请核对原文件。",
        ) from exc
    finally:
        gate.release()


@router.get("/files/{key}")
def describe_file(request: Request, key: str):
    return _load(request, key)


@router.get("/files/{key}/segments/{index}")
def preview_segment(request: Request, key: str, index: int):
    return _load(request, key, index)


@router.get("/files/{key}/station")
def check_station(request: Request, key: str):
    from .iq_station_binding import resolve

    # No transaction spans local H5 I/O. Recheck both access and visibility
    # against one fresh snapshot after reading the selected package.
    status, document = _load(request, key, station=True)
    with read(request, admin=True) as (cx, _):
        return resolve(cx, status, document)
