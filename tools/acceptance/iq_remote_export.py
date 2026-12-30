"""Convert a completed C5 wireless snapshot into an unreviewed IQ research H5.

Offline only. The order is an explicit interpretation of the original bytes.
A complete WSTAT/readback journal is not a wired IQ8CHAIN receipt, proof of RF
silence, an identified trigger, synchronization or formal qualification.
"""

import argparse
import hashlib
import io
import json
import os
import stat
import zlib
from pathlib import Path

from csi_lab.hardware.iq_air_window import SIZE
from csi_lab.signal import iq_h5, iq_replay
from csi_lab.signal.iq import snapshot_quality

from . import iq_remote_report
from .iq_anchor import fingerprint
from .iq_wired import _private

_FILES = (
    "reservation.json",
    "before-snapshot.json",
    "before-release.json",
    "after-release.json",
    "result.json",
    "wireless.iq8",
)
_RATE = 20_000_000
_CENTER = 2_462_000_000
_PAIRS = SIZE // 2


def _local(path):
    path = Path(path).absolute()
    if (
        ".." in path.parts
        or path.drive.startswith("\\\\")
        or any(":" in part for part in path.parts[1:])
        or any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))
    ):
        raise ValueError("请使用无链接的本机路径")
    return path


def _stamp(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("无线台架只接受无链接的普通文件")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _sources(folder):
    """Pin file identity as well as content, including replacement by a byte copy."""
    _local(folder)
    if os.path.lexists(folder / "wireless.partial"):
        raise ValueError("存在未完成的无线段")
    pins = {}
    for name in _FILES:
        path = folder / name
        entry = path.lstat()
        stamp = _stamp(entry)
        limit = SIZE if name == "wireless.iq8" else 8 * 1024 * 1024
        if not 0 < stamp[2] <= limit:
            raise ValueError("无线台架证据尺寸异常")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            # Windows exposes different ctime semantics on handles and paths.
            if not os.path.samestat(entry, opened) or opened.st_size != entry.st_size:
                raise ValueError("无线台架证据在打开时发生替换")
            data = stream.read(limit + 1)
            if (
                len(data) != entry.st_size
                or _stamp(os.fstat(stream.fileno())) != _stamp(opened)
                or _stamp(path.lstat()) != stamp
            ):
                raise ValueError("无线台架证据在读取时发生变化")
        pins[name] = stamp, hashlib.sha256(data).hexdigest()
        if name == "result.json":
            result = json.loads(data)
        elif name == "wireless.iq8":
            raw = data
    return pins, result, raw


def _package(folder, order):
    pins, report, raw = _sources(folder)
    check = iq_remote_report.inspect(folder)
    if not check["passed"]:
        raise ValueError("无线台架核验未通过 · " + check["error"])
    crc = f"{zlib.crc32(raw):08x}"
    sha = pins["wireless.iq8"][1]
    if (
        _sources(folder)[0] != pins
        or len(raw) != SIZE
        or sha != check["sha256"]
        or crc != check["crc32"]
    ):
        raise ValueError("无线台架原始文件已变化")
    # Bind to every checkpoint without publishing private paths, board IDs,
    # run tokens, operation IDs, boot nonces or an unrestricted journal.
    evidence = fingerprint({name: pin[1] for name, pin in pins.items()})
    rid = str(report["round_no"])
    manifest = {
        "package_id": evidence,
        "source": "listen",
        "purpose": "research",
        "review_status": "unreviewed",
        "bs": [],
        "reviews": [],
        "events": {rid: []},
        "sync": "unknown",
        "silence_verified": False,
        "trigger_verified": False,
        "same_event_verified": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "quality": snapshot_quality(raw, _RATE, order),
        "remote": {
            "scope": report["scope"],
            "channel": 11,
            "management_traffic": True,
            "signature": 1,
            "status_before_crc32": report["status_before"]["crc32"],
            "status_after_crc32": report["status_after"]["crc32"],
            "transfer": check["transfer"],
            "snapshot_to_release_ms": check["snapshot_to_release_ms"],
            "elapsed_s": check["elapsed_s"],
            "released": check["released"],
            "restored": check["restored"],
        },
    }
    meta = {
        "item_id": "R1",
        "round_id": rid,
        "segment_id": "1",
        "model": "C5",
        "rate_hz": _RATE,
        "center_hz": _CENTER,
        "sample_count": _PAIRS,
        "order": order,
        "order_verified": False,
        "first_sample": 0,
        "valid_range": [0, _PAIRS],
        "gaps": [],
        "encoding": "int8-interleaved",
        "sha256": sha,
        "crc32": crc,
    }
    return pins, manifest, raw, meta


def _match(package, expected, raw, meta):
    manifest, parts = package
    if (
        len(parts) != 1
        or parts[0][0] != raw
        or fingerprint([manifest, parts[0][1]]) != fingerprint([expected, meta])
    ):
        raise ValueError("无线 IQ H5 复读字节、来源或证据不符")


def archive(
    trial: Path, *, order: str, write: Path | None = None, verify: Path | None = None
) -> dict:
    """Default to a memory-only round trip. Neither mode changes the source files."""
    if order not in ("IQ", "QI"):
        raise ValueError("须显式选择 IQ 或 QI，分量顺序尚未标定")
    if write is not None and verify is not None:
        raise ValueError("写入和复读不能同时指定")
    target = write if write is not None else verify
    if target is not None:
        target = _local(target)
        if target.suffix.lower() not in (".h5", ".hdf5"):
            raise ValueError("请选择 H5 文件")
    folder = _local(trial)
    pins, manifest, raw, meta = _package(folder, order)
    if verify is None:
        data = io.BytesIO()
        iq_h5.write_package(data, manifest, [(raw, meta)])
        data.seek(0)
        _match(iq_h5.read_package(data), manifest, raw, meta)
        payload = data.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        if write is not None:
            if _sources(folder)[0] != pins:
                raise ValueError("无线台架原始文件在转存前已变化")
            _private(target, payload)
    else:
        digest = iq_replay.file_digest(target)
    if target is not None:
        restored = iq_replay.verified_local_package(target, expected_sha256=digest)
        _match(restored, manifest, raw, meta)
    if _sources(folder)[0] != pins:
        raise ValueError("无线台架原始文件在复读期间已变化")
    return {
        "h5_roundtrip": True,
        "h5_sha256": digest,
        "bytes": len(raw),
        **{
            k: meta[k]
            for k in (
                "sample_count",
                "rate_hz",
                "center_hz",
                "sha256",
                "crc32",
                "order",
                "order_verified",
            )
        },
        **{
            k: v
            for k, v in manifest.items()
            if k not in ("package_id", "bs", "reviews", "events")
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("trial", type=Path, help="已成功结束并恢复 CSI 的无线台架目录")
    parser.add_argument(
        "--order",
        choices=("IQ", "QI"),
        required=True,
        help="临时分量解释，不改写原始字节，不代表标定通过",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", type=Path, help="创建新研究 H5 并复读，禁止覆盖")
    mode.add_argument("--verify", type=Path, help="复核已有 H5 与台架证据，不写入")
    args = parser.parse_args(argv)
    try:
        result = archive(
            args.trial, order=args.order, write=args.write, verify=args.verify
        )
    except FileExistsError:
        parser.error("目标已存在，请指定新文件")
    except OSError:
        parser.error("无法读取台架证据或访问 H5 文件")
    except (ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, allow_nan=False, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
