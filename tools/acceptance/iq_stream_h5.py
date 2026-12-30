"""Export a bounded ESR2 spool to a research-only, gap-preserving IQ H5.

Use STREAM_DIRECTORY to test in memory. --write creates a new file, --verify
checks an existing one against the original spool. Never opens a device.
"""

import argparse
import io
import json
import os
from pathlib import Path

from csi_lab.signal import iq_esr2_h5, iq_h5, iq_replay

from .iq_wired import _private


def _bytes(folder, name, limit):
    path = folder / name
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("ESR2 源文件缺失、为空或超过上限")
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        data = stream.read(limit + 1)
        if (
            info.st_nlink != 1
            or not 0 < len(data) == info.st_size <= limit
            or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns
        ):
            raise ValueError("ESR2 文件不是稳定的本地副本")
    return data


def _source(folder):
    folder = Path(folder).absolute()
    if (
        folder.drive.startswith("\\\\")
        or not folder.is_dir()
        or any(p.is_symlink() or p.is_junction() for p in (folder, *folder.parents))
    ):
        raise ValueError("请指定本地 ESR2 归档目录")
    status = json.loads(_bytes(folder, "status.json", 256 * 1024))
    index = _bytes(folder, "index.jsonl", iq_esr2_h5.MAX_INDEX)
    raw = _bytes(folder, "samples.iq8", iq_esr2_h5.MAX_RAW)
    return iq_esr2_h5.package(status, index, raw)


def archive(directory, *, write=None, verify=None):
    """Recheck the raw stream, then compare every exported segment and time point."""
    if write is not None and verify is not None:
        raise ValueError("写入与复读不能同时指定")
    dest = write if write is not None else verify
    if dest is not None:
        dest = Path(dest).absolute()
        if (
            dest.suffix.lower() not in (".h5", ".hdf5")
            or dest.drive.startswith("\\\\")
            or any(p.is_symlink() or p.is_junction() for p in (dest, *dest.parents))
        ):
            raise ValueError("请选择本地 H5 文件")
    manifest, parts = _source(directory)
    if verify is None:
        buf = io.BytesIO()
        iq_h5.write_package(buf, manifest, parts)
        if write is not None:
            _private(dest, buf.getvalue())
        else:
            restored, segments = iq_h5.read_package(buf)
    if dest is not None:
        _, restored, segments = iq_replay.read_local_package(dest)
    summary = iq_esr2_h5.verify(restored, segments)
    if manifest != restored or parts != segments:
        raise ValueError("H5 样本、时间轴或归档信息与 ESR2 来源不一致")
    return {
        "h5_roundtrip": True,
        "purpose": "research",
        "segments": len(segments),
        "sample_sync_verified": False,
        "order_verified": False,
        **summary,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("directory", type=Path)
    opts = cli.add_mutually_exclusive_group()
    opts.add_argument("--write", type=Path)
    opts.add_argument("--verify", type=Path)
    try:
        result = archive(**vars(cli.parse_args(argv)))
    except FileExistsError:
        cli.error("输出文件已存在，请改用 --verify 核对或另选新文件")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        RuntimeError,
        OverflowError,
        RecursionError,
    ):
        cli.error("ESR2 归档或 H5 未通过核验，请检查本地源文件、大小及时间轴")
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
