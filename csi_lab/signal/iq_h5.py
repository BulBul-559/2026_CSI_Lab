"""Portable research export of IQ8 short captures, separate from the CSI H5 schema."""

import hashlib
import itertools
import json
import zlib
from collections import defaultdict

import h5py
import numpy as np

from csi_lab import __version__

from .iq import MAX_SNAPSHOT_BYTES, decode_iq8, snapshot_quality

SCHEMA = "iq-h5/1"
_MAX_JSON = 4 * 1024 * 1024
_MAX_PACKAGE = 256 * 1024 * 1024


def _id(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 128
        or value in (".", "..")
        or "/" in value
        or "\x00" in value
    ):
        raise ValueError("IQ H5 记录 ID 无效")
    return value


def _put(group, key: str, obj):
    data = json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(data) > _MAX_JSON:
        raise ValueError("IQ H5 元数据过大")
    group.create_dataset(key, data=np.bytes_(data))


def _child(group, key: str):
    if key not in group or not isinstance(group.get(key, getlink=True), h5py.HardLink):
        raise ValueError("IQ H5 缺少本地记录")
    data = group[key]
    if isinstance(data, h5py.Dataset) and (data.external or data.is_virtual):
        raise ValueError("IQ H5 不接受外部数据")
    return data


def _json(group, key: str):
    data = _child(group, key)
    if data.shape != () or data.dtype.kind != "S" or data.dtype.itemsize > _MAX_JSON:
        raise ValueError("IQ H5 元数据格式无效")
    return json.loads(data[()].decode("utf-8"))


def _meta(raw: bytes, meta: dict) -> dict:
    decode_iq8(raw, meta["order"])
    for key in ("rate_hz", "center_hz"):
        if type(meta[key]) is not int or meta[key] <= 0:
            raise ValueError("采样率和中心频率须为正整数 Hz")
    first = meta.get("first_sample", 0)
    count = len(raw) // 2
    valid = meta.get("valid_range", [0, count])
    if (
        type(first) is not int
        or first < 0
        or not isinstance(valid, list)
        or len(valid) != 2
        or any(type(n) is not int for n in valid)
        or not 0 <= valid[0] <= valid[1] <= count
    ):
        raise ValueError("IQ H5 段起点或段内有效范围无效")
    computed = {
        "encoding": "int8-interleaved",
        "sample_count": count,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "crc32": f"{zlib.crc32(raw):08x}",
    }
    if any(k in meta and meta[k] != v for k, v in computed.items()):
        raise ValueError("IQ H5 样本数、编码或原始数据摘要不符")
    return {
        **meta,
        **computed,
        "first_sample": first,
        "valid_range": valid,
        "order_verified": meta.get("order_verified", False),
    }


def _check_ranges(parts: list[tuple[bytes, dict]]) -> None:
    ranges = defaultdict(list)
    gaps = {}
    ids = set()
    total = 0
    for raw, meta in parts:
        total += len(raw)
        key = _id(meta["item_id"]), _id(meta["round_id"])
        segment = (*key, _id(meta["segment_id"]))
        if segment in ids:
            raise ValueError("IQ H5 段 ID 重复")
        ids.add(segment)
        first = meta["first_sample"]
        ranges[key].append((first, first + meta["sample_count"]))
        if gaps.setdefault(key, meta.get("gaps", [])) != meta.get("gaps", []):
            raise ValueError("IQ H5 同一接收轮次的缺口记录不一致")
    if not parts or total > _MAX_PACKAGE:
        raise ValueError("IQ H5 快照包须非空且不超过 256 MiB")
    for key, spans in ranges.items():
        for gap in gaps[key]:
            if (
                not isinstance(gap, list)
                or len(gap) != 2
                or any(type(i) is not int for i in gap)
                or not 0 <= gap[0] < gap[1]
            ):
                raise ValueError("IQ H5 缺口范围无效")
            spans.append(tuple(gap))
        spans.sort()
        if any(
            previous[1] != current[0] for previous, current in itertools.pairwise(spans)
        ):
            raise ValueError("IQ H5 同一接收轮次的段重叠或存在未声明的缺口")


def write_package(path, manifest: dict, segments: list[tuple[bytes, dict]]) -> None:
    """Export one run. Each tuple describes one receiver, round and segment.

    valid_range is segment-relative. first_sample and gaps are round-relative,
    in pairs, and all intervals are half-open. This API never publishes a dataset.
    """
    package_id = _id(manifest["package_id"])
    source = _id(manifest["source"])
    parts = [(raw, _meta(raw, meta)) for raw, meta in segments]
    _check_ranges(parts)
    events = manifest.get("events", {})
    if not isinstance(events, dict):
        raise TypeError("IQ H5 事件须按轮次登记")
    with h5py.File(path, "x") as h5:
        h5.attrs.update(
            schema=SCHEMA,
            kind="iq",
            source=source,
            version=__version__,
            units="frequency:Hz,rate:Sa/s,time:us,index:sample_pair",
        )
        pkg = h5.create_group("packages").create_group(package_id)
        _put(
            pkg,
            "manifest_json",
            {
                k: v
                for k, v in manifest.items()
                if k not in ("quality", "reviews", "events")
            },
        )
        _put(pkg, "quality_json", manifest.get("quality", {}))
        _put(pkg, "reviews", manifest.get("reviews", []))
        rounds = pkg.create_group("rounds")
        for rid in sorted(set(events) | {m["round_id"] for _, m in parts}):
            _put(rounds.create_group(_id(rid)), "events", events.get(rid, []))
        for raw, meta in parts:
            rnd = pkg.require_group(
                f"items/{meta['item_id']}/rounds/{meta['round_id']}"
            )
            if "gaps" not in rnd:
                _put(rnd, "gaps", meta.get("gaps", []))
            seg = rnd.require_group("segments").create_group(meta["segment_id"])
            _put(seg, "meta_json", {k: v for k, v in meta.items() if k != "gaps"})
            seg.create_dataset("raw", data=np.frombuffer(raw, np.int8).reshape(-1, 2))


def read_package(path) -> tuple[dict, list[tuple[bytes, dict]]]:
    """Verify and recover short snapshot bytes and provenance without a Hub or database."""
    with h5py.File(path, "r") as h5:
        if h5.attrs.get("schema") != SCHEMA or h5.attrs.get("kind") != "iq":
            raise ValueError("仅支持 IQ H5 快照格式 iq-h5/1")
        packages = _child(h5, "packages")
        if len(packages) != 1:
            raise ValueError("IQ H5 快照须包含一个 Package")
        package_id = next(iter(packages))
        pkg = _child(packages, package_id)
        manifest = _json(pkg, "manifest_json")
        if (
            manifest["package_id"] != package_id
            or manifest["source"] != h5.attrs["source"]
        ):
            raise ValueError("IQ H5 来源或 Package 不匹配")
        manifest["quality"] = _json(pkg, "quality_json")
        manifest["reviews"] = _json(pkg, "reviews")
        rounds = _child(pkg, "rounds")
        manifest["events"] = {
            rid: _json(_child(rounds, rid), "events") for rid in rounds
        }
        items = _child(pkg, "items")
        parts = []
        total = 0
        for iid in items:
            item_rounds = _child(_child(items, iid), "rounds")
            for rid in item_rounds:
                rnd = _child(item_rounds, rid)
                gaps = _json(rnd, "gaps")
                segments = _child(rnd, "segments")
                for sid in segments:
                    seg = _child(segments, sid)
                    meta = _json(seg, "meta_json")
                    if (
                        (
                            meta.get("item_id"),
                            meta.get("round_id"),
                            meta.get("segment_id"),
                        )
                        != (iid, rid, sid)
                        or rid not in manifest["events"]
                        or not {
                            "sha256",
                            "crc32",
                            "sample_count",
                            "encoding",
                            "first_sample",
                            "valid_range",
                        }.issubset(meta)
                    ):
                        raise ValueError("IQ H5 段关联或摘要字段不完整")
                    dataset = _child(seg, "raw")
                    total += dataset.nbytes
                    if (
                        dataset.dtype != np.int8
                        or dataset.ndim != 2
                        or dataset.shape[1] != 2
                        or dataset.nbytes > MAX_SNAPSHOT_BYTES
                        or total > _MAX_PACKAGE
                    ):
                        raise ValueError("IQ H5 快照尺寸不符")
                    raw = dataset[()].tobytes()
                    parts.append((raw, _meta(raw, {**meta, "gaps": gaps})))
        _check_ranges(parts)

        # HDF5 iterates names lexically (1, 10, 100, 2). Preserve opaque
        # IDs, and never merge distinct names such as "1" and "01".
        def segment_order(part):
            meta = part[1]
            rid = meta["round_id"]
            number = int(rid) if rid.isascii() and rid.isdecimal() else None
            return meta["item_id"], number is None, number, rid, meta["first_sample"]

        parts.sort(key=segment_order)
        return manifest, parts


def write_capture(
    path,
    raw: bytes,
    *,
    rate_hz: int,
    order: str,
    center_hz: int,
    metadata: dict | None = None,
):
    """One-receiver convenience API. Export records user-supplied order as unverified by default."""
    meta = dict(metadata or {})
    if "quality" not in meta:
        meta["quality"] = snapshot_quality(raw, rate_hz, order)
    rid = meta.setdefault("round_id", "1")
    meta.setdefault("item_id", "1")
    meta.setdefault("segment_id", "1")
    manifest = {
        "package_id": meta.pop("package_id", "1"),
        "source": meta.pop("source", "offline"),
        "reviews": meta.pop("reviews", []),
        "quality": meta.pop("quality", {}),
        "events": {rid: meta.pop("events", [])},
    }
    meta.update(rate_hz=rate_hz, center_hz=center_hz, order=order)
    write_package(path, manifest, [(raw, meta)])


def read_capture(path) -> tuple[bytes, dict]:
    manifest, parts = read_package(path)
    if len(parts) != 1:
        raise ValueError("IQ H5 包含多段，请使用 read_package")
    raw, meta = parts[0]
    return raw, {**meta, **manifest, "events": manifest["events"][meta["round_id"]]}
