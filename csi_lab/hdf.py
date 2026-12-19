"""Write only frozen selections. At most one source Package is decoded at a time."""

import json
from hashlib import sha256

import h5py
import numpy as np

from multi_view import TEMPLATE

from . import analysis, processing
from .http import find, require
from .matrix import radio_key
from .store import encode, rows

CONTRACT = "csi_lab_measurement_hdf5"
SCHEMA = "1.0.0"


def template_digest(spec):
    if not spec["recipe"]["processing"]["template"]:
        return None
    require(TEMPLATE is not None, 422, "BAD_TEMPLATE", "缺少模板")
    return sha256(TEMPLATE.astype("<c8").tobytes()).hexdigest()


def extract(store, group, cell, spec):
    with store.transaction() as cx:
        bundle = analysis.source(store, cx, cell["package_id"])
        pkg, manifest, _, _ = bundle
        asset = find(cx, "asset", pkg["manifest_asset_id"])
        require(
            asset["sha256"] == cell["manifest_sha256"]
            and pkg["station_id"] == cell["station_id"]
            and radio_key(json.loads(manifest["session"]["config"])) == group["config"],
            409,
            "SOURCE_CHANGED",
            "原始数据或配置不一致",
        )
        review = find(cx, "review", cell["review_id"])
        require(
            review["package_id"] == pkg["package_id"]
            and review["decision"] == "accepted",
            409,
            "BAD_REVIEW",
            "审核记录不匹配",
        )
        reports = rows(
            cx,
            "SELECT q.* FROM review_quality v JOIN quality q USING(quality_id) WHERE review_id=?",
            review["review_id"],
        )
    request = analysis.Preview(roles=spec["roles"], **spec["recipe"])
    values = analysis.compute(bundle, request)
    return bundle, values, review, reports


def initialize(parent, g, spec):
    k, hz = processing.axis(g["config"])
    freq = parent.create_group("frequency")
    freq["frequencies_hz"] = hz
    freq["subcarrier_indices"] = k
    freq["center_frequency_hz"] = int(hz[0] - k[0] * (hz[1] - hz[0]))
    freq["subcarrier_spacing_hz"] = int(hz[1] - hz[0])
    freq["bandwidth_hz"] = (
        20000000 if g["config"]["ltf"] == "force_lltf" else g["config"]["bandwidth_hz"]
    )
    freq["primary_hz"] = g["config"]["primary_hz"]
    parent["radio"] = encode(g["config"])
    top = parent.create_group("topology")
    top["tx_ids"] = g["tx_ids"]
    top["roles"] = spec["roles"]
    txs = [g["tx"][i] for i in g["tx_ids"]]
    targets = [g["targets"][i] for i, _ in g["rounds"]]
    if targets:
        top["location_ids"] = [r["location_id"] for r in targets]
    top["round_no"] = [n for _, n in g["rounds"]]
    for name, sites in [("tx", txs), ("rx", targets)]:
        top[name + "_positions_m"] = np.asarray(
            [[p[k] for k in "xyz"] for p in sites], dtype=float
        ).reshape(-1, 3)
        if sites:
            top[name + "_labels"] = [r["code"] for r in sites]
    data = parent.create_group("dataset")
    data.attrs.update(
        layout=spec["layout"],
        index_order=encode(g["axes"]),
        coherent=False,
        tx_time_multiplexed=True,
    )
    shape = tuple(g["shape"])
    data.create_dataset("cfr", shape, dtype="<c8", compression="lzf")
    data.create_dataset(
        "valid_mask", shape[:-1], dtype="?", fillvalue=False, compression="lzf"
    )
    data.create_dataset(
        "tone_mask", shape, dtype="?", fillvalue=False, compression="lzf"
    )
    capture = parent.create_group("capture")
    shape = (
        (len(g["cells"]) * len(spec["roles"]),)
        if spec["layout"] == "independent"
        else (shape[0], shape[1], len(spec["roles"]))
    )
    capture.create_dataset("sources", shape, dtype=h5py.string_dtype("utf-8"))
    return data, capture


def write_package(root, group, spec, cell, number, store, data, capture):
    bundle, v, review, reports = extract(store, group, cell, spec)
    pkg, manifest, index, lanes = bundle
    k, _, events, _, _, params, output, choice, factor = v
    pid = cell["package_id"]
    arc = root["packages"].create_group(pid)
    arc["manifest"] = encode(manifest)
    arc["events"] = encode(index)
    arc["review"] = encode(review)
    root["quality"][pid] = encode(reports)
    process = root["processing"].create_group(pid)
    process["parameters"] = encode(params)
    process["choice"] = encode(choice)
    process["window"] = encode(events)
    if factor is not None:
        process["template_k"] = k
        process["correction"] = factor
        process.attrs.update(source="he20_com13.csv", unit="complex rotation")
    for di, role in enumerate(spec["roles"]):
        item = next(i for i in pkg["items"] if i["role"] == role)
        base = arc.create_group(item["item_id"])
        base.attrs["role"] = role
        frames = lanes[role]
        cfg = group["config"]
        # Keep the original indices, even for excluded rows with incompatible lengths.
        sig = base.create_dataset(
            "cfr", (len(frames), len(k)), dtype="<c8", compression="lzf"
        )
        valid = np.ones(len(frames), bool)
        for e in index["excluded"][role]:
            valid[e["source_index"]] = False
        sig[valid, :] = processing.decode(
            [f for i, f in enumerate(frames) if valid[i]], cfg
        )
        base["valid_mask"] = valid
        for name in ("seq", "tx_us", "drops", "rssi", "invalid", "source_index"):
            base[name] = [getattr(f, name) for f in frames]
        base["noise_floor"] = [
            f.noise_floor if f.noise_floor is not None else np.nan for f in frames
        ]
        val = output[role]
        single = spec["recipe"]["strategy"] != "sequence"
        if spec["layout"] == "independent":
            row = number * len(spec["roles"]) + di
            location = (row,)
            dest = (row,)
        else:
            location = (cell["row"], cell["column"], di)
            dest = location[:2]
        if not single:
            dest += (slice(0, len(val)),)
        if spec["layout"] != "independent" and len(spec["roles"]) > 1:
            dest += (di,)
        data["cfr"][dest] = val[0] if single else val
        data["valid_mask"][dest] = True
        data["tone_mask"][dest] = True
        capture["sources"][location] = encode(
            {
                **cell,
                "role": role,
                "item": item,
                "arrival": json.loads(manifest["run"]["arrival"]),
                "session_id": manifest["run"]["session_id"],
                "contributors": [
                    events[j]["source_index"][role] for j in choice["indices"]
                ],
                "weights": choice["weights"],
            }
        )


def export(store, path, snapshot, meta, progress):
    spec = snapshot["spec"]
    require(
        template_digest(spec) == snapshot["template_digest"],
        409,
        "SOURCE_CHANGED",
        "模板已更新",
    )
    count = 0
    with h5py.File(path, "x") as f:
        for name in ("meta", "packages", "processing", "quality", "groups"):
            f.create_group(name)
        for key, val in {
            "contract_name": CONTRACT,
            "schema_version": SCHEMA,
            **meta,
        }.items():
            f["meta"][key] = val
        f["scene"] = encode(snapshot["scene"])
        f["manifest"] = encode(snapshot)
        f["processing"]["recipe"] = encode(spec["recipe"])
        f["processing"].attrs["version"] = processing.VERSION
        for gid, g in snapshot["groups"].items():
            data, capture = initialize(f["groups"].create_group(gid), g, spec)
            for n, cell in enumerate(g["cells"]):
                progress(count)
                write_package(f, g, spec, cell, n, store, data, capture)
                count += 1
        f.flush()
    progress(count)
    with h5py.File(path, "r") as f:
        for gid, g in snapshot["groups"].items():
            d = f["groups"][gid]["dataset"]
            if tuple(g["shape"]) != d["cfr"].shape:
                raise ValueError("输出维度不一致")
            expected = sum(
                (spec["recipe"]["last"] or c["target_count"])
                - spec["recipe"]["first"]
                + 1
                if spec["recipe"]["strategy"] == "sequence"
                else 1
                for c in g["cells"]
            ) * len(spec["roles"])
            mask = d["valid_mask"]
            if (
                mask.size
                and sum(np.count_nonzero(mask[s]) for s in mask.iter_chunks())
                != expected
            ):
                raise ValueError("输出有效掩码不一致")
