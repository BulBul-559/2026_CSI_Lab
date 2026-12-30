"""Read named HDF5 slices only. Never accept filesystem or object paths from the client."""

import json
import math
import re
from contextlib import contextmanager
from typing import Literal

import h5py
import numpy as np
from pydantic import Field

from . import calibration
from . import processing as dsp
from .hdf import CONTRACT, SCHEMA
from .http import Body, Label, Problem, require
from .matrix import radio_key, scene_axes

SIM = ("sionna_measurement_sim_hdf5", "2.3.0")
SIM_AXES = ["snapshot", "tx", "rx", "rx_ant", "tx_ant", "subcarrier"]
LIMIT = 65536


class Slice(Body):
    group_id: Label
    signal: Literal["processed", "raw", "estimated", "truth"]
    indices: dict[str, int] = Field(default_factory=dict)
    ranges: dict[str, list[int]] = Field(default_factory=dict)
    processing: dsp.Options = Field(default_factory=dsp.Options)


def check(ok, field):
    require(ok, 422, "BAD_H5", "不支持或损坏的 H5 字段 · " + str(field)[:128])


@contextmanager
def opened(path):
    try:
        with h5py.File(path, "r") as f:
            yield f
    except Problem:
        raise
    except Exception as exc:
        raise Problem(422, "BAD_H5", "文件读取失败，请核对格式、字段及完整性") from exc


def child(group, name):
    check(
        re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", name)
        and isinstance(group.get(name, getlink=True), h5py.HardLink),
        name,
    )
    obj = group[name]
    if isinstance(obj, h5py.Group):
        return obj
    check(
        isinstance(obj, h5py.Dataset) and not obj.is_virtual and not obj.external, name
    )
    plist = obj.id.get_create_plist()
    check(
        all(
            plist.get_filter(i)[0] in (1, 2, 3, 32000)
            for i in range(plist.get_nfilters())
        ),
        name,
    )
    check(
        obj.dtype.itemsize <= 4096
        and (
            not obj.chunks or math.prod(obj.chunks) * obj.dtype.itemsize <= 64 * 1024**2
        ),
        name,
    )
    return obj


def verify(f):
    # Check unreferenced objects too. Bound work even for cyclic hard links.
    seen = set()
    pending = [f]
    count = 0
    while pending:
        g = pending.pop()
        address = h5py.h5o.get_info(g.id).addr
        if address in seen:
            continue
        seen.add(address)
        count += len(g)
        check(count <= 2000000, "对象数量")
        for key in g:
            obj = child(g, key)
            if isinstance(obj, h5py.Group):
                pending.append(obj)


def at(f, path):
    for name in path.split("/"):
        f = child(f, name)
    return f


def doc(f, path):
    obj = at(f, path)
    check(obj.shape == (), path)
    s = obj.asstr()[()]
    check(len(s) < 4 * 1024**2, path)
    return s


def topo(g, axis, count):
    a = at(g, "topology/" + axis + "_positions_m")
    check(count <= 100000 and a.shape == (count, 3) and a.dtype.kind in "fiu", axis)
    xyz = a[:]
    check(np.isfinite(xyz).all(), axis)
    if not count:
        return []
    b = at(g, "topology/" + axis + "_labels")
    check(b.shape == (count,), axis)
    return [
        {"code": v, "xyz_m": p} for v, p in zip(b.asstr()[:], xyz.tolist(), strict=True)
    ]


def calibration_info(processing):
    """Older files have the per-package coefficients without a card or digest."""
    card = None
    expected = processing.attrs.get("template_digest")
    if "calibration" in processing:
        card = json.loads(doc(processing, "calibration"))
        check(
            isinstance(card, dict) and isinstance(card.get("sha256"), str),
            "calibration",
        )
        check(expected is None or card["sha256"] == expected, "template_digest")
        expected = card["sha256"]
    if expected is not None:
        check(
            isinstance(expected, str) and re.fullmatch("[a-f0-9]{64}", expected),
            "template_digest",
        )
    return card, expected


def check_template_link(g, package, pid, k, freq):
    """Match the coefficient grid to both the captured link and the published axes."""
    manifest = json.loads(doc(package, "manifest"))
    check(manifest["package_id"] == pid, "package_id")
    cfg = json.loads(manifest["session"]["config"])
    radio = json.loads(doc(g, "radio"))
    captured = radio_key(cfg)
    check(isinstance(radio, dict), "radio")
    radio.setdefault("direction", "DL")
    for key in sorted(captured.keys() | radio.keys()):
        check(
            key in captured and key in radio and radio[key] == captured[key],
            "radio/" + key,
        )
    tx = [json.loads(d["mapping"]) for d in manifest["devices"] if d["role"] == "tx"]
    key = calibration.family(calibration.archived_tx(manifest))
    check(len(tx) == 1 and key is not None, "tx/firmware_id")
    reason = calibration.mismatch(cfg, tx[0]["firmware_id"], k)
    check(not reason, "radio · " + reason)
    expected_k, expected_hz = dsp.axis(cfg)
    check(np.array_equal(k, expected_k), "subcarrier_indices")
    check(np.array_equal(freq, expected_hz), "frequencies_hz")
    grid = child(g, "frequency")
    for name, value in {
        "center_frequency_hz": cfg["center_hz"],
        "primary_hz": cfg["primary_hz"],
        "bandwidth_hz": cfg["bandwidth_hz"],
        "subcarrier_spacing_hz": expected_hz[1] - expected_hz[0],
    }.items():
        field = child(grid, name)
        check(field.shape == () and field[()] == value, name)
    return key


def embedded_correction(processing, pid, k, key):
    group = child(processing, pid)
    require("correction" in group, 422, "BAD_TEMPLATE", "文件未内嵌此配置的模板")
    corr = child(group, "correction")
    indices = child(group, "template_k")
    check(corr.shape == k.shape and corr.dtype.kind == "c", "correction")
    check(
        indices.shape == k.shape
        and indices.dtype.kind in "iu"
        and np.array_equal(indices[:], k),
        "template_k",
    )
    factor = corr[:]
    check(
        np.isfinite(factor).all() and np.allclose(abs(factor), 1, atol=1e-6, rtol=0),
        "correction",
    )
    if "correction_sha256" in group.attrs:
        check(
            group.attrs["correction_sha256"] == calibration.digest(factor),
            "correction_sha256",
        )
    card, expected = calibration_info(processing)
    if card and "references" in card:
        cards = card["references"]
        check(
            isinstance(cards, dict)
            and set(cards) == set(calibration.NAMES)
            and calibration.combined_digest(cards) == expected,
            "template_digest",
        )
        card = cards[key]
        expected = card["sha256"]
    # Files predating per-link references were calibrated only on S31.
    check((card or {}).get("family", "s31") == key, "tx/firmware_id")
    if card and "source" in group.attrs:
        check(card["source"] == group.attrs["source"], "template/source")
    if expected is not None:
        # The card covers all 245 slots, including the three unused central ones.
        check(np.array_equal(k, calibration.K), "template_k")
        full = np.ones(245, dtype=np.complex64)
        full[calibration.K + 122] = factor
        check(calibration.digest(full) == expected, "template_digest")
    return factor


def describe(path, external=False):
    with opened(path) as f:
        if external:
            verify(f)
        pair = doc(f, "meta/contract_name"), doc(f, "meta/schema_version")
        check(pair in (SIM, (CONTRACT, SCHEMA)), "contract_name / schema_version")
        sim = pair == SIM
        groups = {}
        if sim:
            keys = ["simulation"]
        else:
            root = child(f, "groups")
            check(0 < len(root) <= 256, "groups")
            keys = list(root)
        for gid in keys:
            g = f if sim else at(f, "groups/" + gid)
            cfr = at(g, "observation/cfr_est" if sim else "dataset/cfr")
            shape = cfr.shape
            check(
                cfr.dtype.kind == "c"
                and 2 <= len(shape) <= 6
                and 1 < shape[-1] <= 8192,
                "cfr",
            )
            freq = at(g, "frequency/frequencies_hz")
            check(
                freq.shape == (shape[-1],) and freq.dtype.kind in "fiu",
                "frequencies_hz",
            )
            hz = freq[:].astype(float)
            check(np.isfinite(hz).all() and (np.diff(hz) > 0).all(), "frequencies_hz")
            up = False
            if sim:
                axes = SIM_AXES
                truth = at(g, "channel/truth/cfr")
                check(
                    len(shape) == 6
                    and truth.shape == shape[1:]
                    and truth.dtype.kind == "c",
                    "truth",
                )
                check(at(g, "observation/valid_mask").shape == shape[:3], "valid_mask")
                nt, nr = shape[1:3]
                roles = []
                radio = {}
                rounds = []
                k = (hz - float(at(g, "frequency/center_frequency_hz")[()])) / float(
                    at(g, "frequency/subcarrier_spacing_hz")[()]
                )
            else:
                ds = child(g, "dataset")
                axes = json.loads(ds.attrs["index_order"])
                flat = ds.attrs["layout"] == "independent"
                roles = at(g, "topology/roles")
                check(roles.shape in ((1,), (2,)), "roles")
                roles = roles.asstr()[:].tolist()
                radio = json.loads(doc(g, "radio"))
                direction = radio.get("direction", "DL")
                check(direction in ("UL", "DL"), "direction")
                up = direction == "UL"
                if "direction" in g or "direction" in ds.attrs or up:
                    check(
                        json.loads(ds.attrs["scene_index_order"]) == scene_axes(axes),
                        "scene_index_order",
                    )
                    check(
                        doc(g, "direction") == direction == ds.attrs.get("direction"),
                        "direction",
                    )
                    check(
                        ds.attrs.get("tx_role") == ("UE" if up else "BS")
                        and ds.attrs.get("rx_role") == ("BS" if up else "UE"),
                        "tx_role / rx_role",
                    )
                bs_name, ue_name = ("rx", "tx") if up else ("tx", "rx")
                nt = at(g, f"topology/{bs_name}_positions_m").shape[0]
                nr = at(g, f"topology/{ue_name}_positions_m").shape[0]
                check(nt <= 10000 and nr <= 100000, "topology")
                r = at(g, "topology/round_no")
                check(r.shape == (nr,), "round_no")
                rounds = r[:].tolist()
                want = ["link"] if flat else ["sample", "bs" if up else "tx"]
                if "snapshot" in axes:
                    want += ["snapshot"]
                if not flat and not up and len(roles) > 1:
                    want += ["role"]
                check(
                    axes == want + ["subcarrier"] and len(shape) == len(axes),
                    "index_order",
                )
                check(flat or shape[:2] == (nr, nt), "topology")
                check("role" not in axes or shape[-2] == len(roles), "role")
                check(
                    at(g, "capture/sources").shape
                    == ((shape[0],) if flat else (nr, nt, 1 if up else len(roles))),
                    "capture/sources",
                )
                check(
                    child(ds, "valid_mask").shape == shape[:-1]
                    and child(ds, "tone_mask").shape == shape,
                    "mask",
                )
                sub = at(g, "frequency/subcarrier_indices")
                check(sub.shape == freq.shape, "subcarrier_indices")
                k = sub[:]
            check(np.isfinite(k).all(), "subcarrier")
            groups[gid] = {
                "axes": axes,
                "shape": shape,
                "roles": roles,
                "rounds": rounds,
                "radio": radio,
                "tx": topo(g, "tx", nr if up else nt),
                "rx": topo(g, "rx", nt if up else nr),
                "frequencies_hz": hz.tolist(),
                "subcarrier_indices": k.tolist(),
            }
            if not sim:
                groups[gid].update(
                    direction=direction,
                    scene_axes=scene_axes(axes),
                    tx_role="UE" if up else "BS",
                    rx_role="BS" if up else "UE",
                )
        result = {
            "contract_name": pair[0],
            "schema_version": pair[1],
            "groups": groups,
            "source_kind": "simulation" if sim else "measurement",
            "signals": ["estimated", "truth"] if sim else ["processed", "raw"],
            "size_bytes": path.stat().st_size,
        }
        if not sim:
            card, _ = calibration_info(child(f, "processing"))
            result.update(
                calibration=card,
                recipe=json.loads(doc(f, "processing/recipe")),
                scene=json.loads(
                    doc(
                        f,
                        "scene/descriptor"
                        if isinstance(child(f, "scene"), h5py.Group)
                        else "scene",
                    )
                ),
                completeness=doc(f, "meta/completeness"),
                note=doc(f, "meta/note"),
            )
        json.dumps(result, allow_nan=False)
        return result


def interval(q, key, n):
    if key in q.ranges:
        r = q.ranges[key]
        require(
            len(r) == 2 and 0 <= r[0] < r[1] <= n and key not in q.indices,
            422,
            "RANGE",
            "范围越界 · " + key,
        )
        return slice(*r)
    if key == "subcarrier" and key not in q.indices:
        return slice(0, n)
    i = q.indices.get(key, 0)
    require(0 <= i < n, 422, "RANGE", "下标越界 · " + key)
    return i


def read_slice(path, meta, q):
    require(
        q.group_id in meta["groups"] and q.signal in meta["signals"],
        422,
        "BAD_SIGNAL",
        "配置组或信号不可用",
    )
    m = meta["groups"][q.group_id]
    sim = meta["source_kind"] == "simulation"
    raw = q.signal == "raw"
    shape = dict(zip(m["axes"], m["shape"], strict=True))
    if q.signal == "truth":
        shape.pop("snapshot")
    if raw:
        shape.pop("snapshot", None)
    extra = set(q.indices) | set(q.ranges)
    require(
        extra <= set(shape) | ({"event"} if raw else set())
        and set(q.ranges) <= {"snapshot", "event", "subcarrier"},
        422,
        "AXIS_NOT_PRESENT",
        "没有指定的轴或该轴不支持范围",
    )
    require(
        q.signal != "processed" or not any(q.processing.model_dump().values()),
        422,
        "REPROCESS",
        "请从原始包重新处理",
    )
    freq = np.asarray(m["frequencies_hz"])
    k = np.asarray(m["subcarrier_indices"])
    tone = interval(q, "subcarrier", len(k))
    if isinstance(tone, int):
        tone = slice(tone, tone + 1)
    pos = {a: interval(q, a, n) for a, n in shape.items() if a != "subcarrier"}
    info = {}
    original = None
    coordinates = {}
    factor = None
    with opened(path) as f:
        if sim:
            samples = at(
                f,
                "observation/cfr_est"
                if q.signal == "estimated"
                else "channel/truth/cfr",
            )
            idx = tuple(pos.values())
            coordinates = {a: m[a][pos[a]] for a in ("tx", "rx")}
        else:
            g = at(f, "groups/" + q.group_id)
            flat = "link" in pos
            up = m.get("direction") == "UL"
            loc = (
                (pos["link"],)
                if flat
                else (pos["sample"], pos["bs" if up else "tx"], pos.get("role", 0))
            )
            source = at(g, "capture/sources").asstr()[loc]
            if not flat:
                coordinates = {"target": m["tx" if up else "rx"][loc[0]]}
            require(source, 409, "MISSING", "此 UE 位置与基站没有入选记录")
            info = json.loads(source)
            check(
                info.get("direction", "DL")
                == m["direction"]
                == info["arrival"].get("direction", "DL"),
                "direction",
            )
            bs = info["arrival"]["tx"]
            ue = info["item"]["placement"]
            coordinates.update(tx=ue if up else bs, rx=bs if up else ue)
            pid = info["package_id"]
            package = child(child(f, "packages"), pid)
            current = "items" in package
            item = child(
                child(package, "items") if current else package, info["item"]["item_id"]
            )
            raw_field = "cfr_raw" if current else "cfr"
            if current:
                info["source_indices"] = info["contributors"]
                info["contributors"] = info["raw_rows"]
            info["review"] = json.loads(doc(package, "review"))
            info["quality"] = json.loads(doc(child(f, "quality"), pid))
            info["raw_count"] = child(item, raw_field).shape[0]
            # Never reapply compensation to published values. Validate their
            # provenance as well as raw previews, leaving unprocessed CSI readable.
            template = meta["recipe"].get("processing", {}).get("template", False)
            card = meta.get("calibration")
            if (raw and q.processing.template) or (not raw and (template or card)):
                require(
                    template is True,
                    422,
                    "BAD_TEMPLATE",
                    "processing/recipe 未启用模板",
                )
                check(
                    card is None or card.get("enabled") is True, "calibration/enabled"
                )
                family = check_template_link(g, package, pid, k, freq)
                correction = embedded_correction(child(f, "processing"), pid, k, family)
                if raw:
                    factor = correction
            if raw:
                samples = child(item, raw_field)
                idx = (interval(q, "event", info["raw_count"]),)
            else:
                samples = at(g, "dataset/cfr")
                idx = tuple(pos.values())
        length = math.prod(i.stop - i.start for i in idx if isinstance(i, slice))
        require(
            length * len(k) <= LIMIT,
            413,
            "PAGE_LIMIT",
            "请缩小时间窗口",
            max_rows=LIMIT // len(k),
        )
        check(samples.dtype.kind == "c" and samples.shape[-1] == len(freq), "cfr")
        if sim:
            valid = (
                at(f, "observation/valid_mask")[idx[:3]]
                if q.signal == "estimated"
                else True
            )
        elif raw:
            valid = child(item, "valid_mask")[idx]
            for name in ("seq", "tx_us", "rssi", "drops", "source_index"):
                info[name] = np.atleast_1d(child(item, name)[idx]).tolist()
        else:
            valid = at(g, "dataset/valid_mask")[idx]
        mask = np.atleast_1d(valid).astype(bool)
        z = samples[idx].reshape(length, len(k))
        tones = np.broadcast_to(mask[:, None], z.shape).copy()
        if not sim and not raw:
            tones &= at(g, "dataset/tone_mask")[idx].reshape(z.shape).astype(bool)
        check(np.isfinite(z[tones]).all(), "nonfinite cfr")
        z[~tones] = 0
        params = None
        if any(q.processing.model_dump().values()):
            require(mask.any(), 409, "MISSING", "所选窗口无有效包")
            original = z.copy()
            z[mask], params = dsp.process(
                z[mask], k, q.processing, factor, amplitude_floor=1e-30 if sim else 1
            )
        values = z[:, tone]
        result = {
            "source_kind": meta["source_kind"],
            "signal": q.signal,
            "direction": m.get("direction"),
            "axes": ["event" if raw else "snapshot", "subcarrier"]
            if raw or "snapshot" in pos
            else ["subcarrier"],
            "shape": list(
                values.shape if raw or "snapshot" in pos else values.shape[1:]
            ),
            "units": "complex CFR",
            "frequencies_hz": freq[tone].tolist(),
            "subcarrier_indices": k[tone].tolist(),
            "coordinates": coordinates,
            "provenance": info,
            "valid_mask": mask.tolist(),
            "tone_mask": tones[:, tone].ravel().tolist(),
            "real": values.real.ravel().tolist(),
            "imag": values.imag.ravel().tolist(),
            "params": params,
        }
        if original is not None:
            result["original"] = {
                "i": original[:, tone].real.ravel().tolist(),
                "q": original[:, tone].imag.ravel().tolist(),
            }
        json.dumps(result, allow_nan=False)
        return result
