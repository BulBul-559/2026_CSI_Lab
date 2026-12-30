"""Write only frozen selections. At most one source Package is decoded at a time."""

import json
from hashlib import sha256

import h5py
import numpy as np

from . import analysis, calibration, processing
from .http import find, require
from .matrix import radio_key, scene_axes
from .store import encode, rows

CONTRACT = "csi_lab_measurement_hdf5"
SCHEMA = "1.0.0"


def references(snapshot):
    keys = {
        cell.get("template_family", "s31")
        for group in snapshot["groups"].values()
        for cell in group["cells"]
    }
    return calibration.describe_set(keys or {"s31"})


def template_digest(spec, snapshot=None):
    if not spec["recipe"]["processing"]["template"]:
        return None
    # Pre-C5 snapshots and the legacy field benchmark use COM13 only.
    if snapshot is None:
        return calibration.digest(calibration.checked())
    return references(snapshot)["sha256"]


def extract(store, group, cell, spec):
    with store.transaction() as cx:
        bundle = analysis.source(store, cx, cell["package_id"])
        pkg, manifest, _, _ = bundle
        asset = find(cx, "asset", pkg["manifest_asset_id"])
        cfg = json.loads(manifest["session"]["config"])
        require(
            asset["sha256"] == cell["manifest_sha256"]
            and pkg["station_id"] == cell["station_id"]
            and radio_key(cfg) == radio_key(group["config"])
            and cfg.get("leg", "DL") == cell.get("leg", "DL")
            and all(
                any(
                    i["role"] == role and i["device_id"] == lane["device_id"]
                    for i in pkg["items"]
                    for lane in cfg["rx"]
                    if lane["role"] == role
                )
                for role in cell.get("roles", spec["roles"])
            ),
            409,
            "SOURCE_CHANGED",
            "原始数据或配置不一致",
        )
        review = find(cx, "review", cell["review_id"])
        from .revisions import notes

        review["annotations"] = [
            n
            for n in notes(cx, cell["package_id"])
            if n["annotation_id"] <= (cell.get("annotation_id") or "")
        ]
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
    request = analysis.Preview(roles=cell.get("roles", spec["roles"]), **spec["recipe"])
    values = analysis.compute(bundle, request)
    return bundle, values, review, reports


def initialize(parent, g, spec):
    k, hz = processing.axis(g["config"])
    freq = parent.create_group("frequency")
    freq["frequencies_hz"] = hz.astype("<f8")
    freq["subcarrier_indices"] = k.astype("<i4")
    freq["center_frequency_hz"] = int(hz[0] - k[0] * (hz[1] - hz[0]))
    freq["subcarrier_spacing_hz"] = int(hz[1] - hz[0])
    freq["bandwidth_hz"] = (
        20000000 if g["config"]["ltf"] == "force_lltf" else g["config"]["bandwidth_hz"]
    )
    freq["primary_hz"] = g["config"]["primary_hz"]
    direction = g["config"].get("direction", "DL")
    up = direction == "UL"
    parent["radio"] = encode(g["config"])
    parent["direction"] = direction
    top = parent.create_group("topology")
    top["bs_site_ids"] = g["tx_ids"]
    top["tx_site_ids"] = (
        top["bs_site_ids"] if not up else [loc for loc, _ in g["rounds"]]
    )
    top["roles"] = spec["roles"]
    txs = [g["tx"][i] for i in g["tx_ids"]]
    targets = [g["targets"][i] for i, _ in g["rounds"]]
    if targets:
        top["location_ids"] = [r["location_id"] for r in targets]
        top["ue_location_ids"] = top["location_ids"]
    top["round_no"] = [n for _, n in g["rounds"]]
    top.create_dataset(
        "round_ids", data=[str(n) for _, n in g["rounds"]], dtype=h5py.string_dtype()
    )
    for name, sites in [("bs", txs), ("ue", targets)]:
        top[name + "_positions_m"] = np.asarray(
            [[p[k] for k in "xyz"] for p in sites], dtype=float
        ).reshape(-1, 3)
        if sites:
            top[name + "_labels"] = [r["code"] for r in sites]
    # Keep the matrix indexed by UE then BS in either direction. Expose
    # actual signal endpoints separately, without copying coordinate data.
    for physical, logical in [
        ("tx", "ue" if up else "bs"),
        ("rx", "bs" if up else "ue"),
    ]:
        for suffix in ("_positions_m", "_labels"):
            if logical + suffix in top:
                top[physical + suffix] = top[logical + suffix]
    data = parent.create_group("dataset")
    data.attrs.update(
        layout=spec["layout"],
        index_order=encode(g["axes"]),
        scene_index_order=encode(scene_axes(g["axes"])),
        direction=direction,
        tx_role="UE" if up else "BS",
        rx_role="BS" if up else "UE",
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
    lanes = 1 if up else len(spec["roles"])
    shape = (
        (len(g["cells"]) * lanes,)
        if spec["layout"] == "independent"
        else (shape[0], shape[1], lanes)
    )
    capture.create_dataset("sources", shape, dtype=h5py.string_dtype("utf-8"))
    capture.create_dataset(
        "events",
        (0,),
        maxshape=(None,),
        chunks=(1024,),
        compression="lzf",
        dtype=[
            ("row", "<u4"),
            ("bs" if up else "tx", "<u4"),
            ("role", "<u4"),
            ("snapshot", "<u4"),
            ("source_index", "<u4"),
            ("seq", "<u4"),
            ("tx_us", "<u4"),
            ("weight", "<f8"),
        ],
    )
    return data, capture


def write_package(root, group, spec, cell, number, store, data, capture):
    bundle, v, review, reports = extract(store, group, cell, spec)
    pkg, manifest, index, lanes = bundle
    k, _, events, _, _, params, output, choice, factor = v
    pid = cell["package_id"]
    arc = root["packages"].create_group(pid)
    items = arc.create_group("items")
    arc["manifest"] = encode(manifest)
    arc["events"] = encode(index)
    arc["review"] = encode(review)
    root["quality"][pid] = encode(reports)
    process = root["processing"].create_group(pid)
    process["parameters"] = encode(params)
    process["choice"] = encode(choice)
    process["window"] = encode(events)
    if factor is not None:
        full = np.ones(245, dtype=np.complex64)
        full[k + 122] = factor
        key = calibration.family(calibration.archived_tx(manifest))
        desc = json.loads(root["processing/calibration"][()])
        bound = desc["references"].get(key) if "references" in desc else desc
        require(
            bound
            and bound["family"] == key == cell.get("template_family", "s31")
            and calibration.digest(full) == bound["sha256"],
            409,
            "SOURCE_CHANGED",
            "写入期间模板已变更",
        )
        process.attrs["correction_sha256"] = calibration.digest(factor)
        process["template_k"] = k
        process["correction"] = factor
        process.attrs.update(source=bound["source"], unit="complex rotation")
    roles = cell.get("roles", spec["roles"])
    actual = json.loads(manifest["session"]["config"])
    for di, role in enumerate(roles):
        item = next(i for i in pkg["items"] if i["role"] == role)
        # Management notes are mutable. Only publish the validated snapshot,
        # even if a phone edits an Item while the export is in the queue.
        item.pop("version", None)
        item["note"] = cell.get("item_notes", {}).get(role, "")
        arrival = json.loads(manifest["run"]["arrival"])
        for revision in review.get("annotations", []):
            if revision["xyz_m"] is None:
                continue
            sites = [arrival["tx"], *arrival.get("rx", [])]
            if "physical_tx" in arrival:
                sites.extend([arrival["physical_tx"], *arrival["physical_rx"]])
            if "receiver" in item["placement"]:
                sites.append(item["placement"]["receiver"])
            for site in sites:
                if site.get("role", "tx") == revision["role"]:
                    site.update(xyz_m=revision["xyz_m"], source="annotation")
            if revision["role"] == role:
                item["placement"].update(xyz_m=revision["xyz_m"], source="annotation")
        base = items.create_group(item["item_id"])
        base.attrs["role"] = role
        frames = lanes[role]
        cfg = group["config"]
        valid = np.ones(len(frames), bool)
        for e in index["excluded"][role]:
            valid[e["source_index"]] = False
        frames = [f for i, f in enumerate(frames) if valid[i]]
        base.create_dataset(
            "cfr_raw",
            data=processing.decode(frames, cfg),
            dtype="<c8",
            compression="lzf",
        )
        base["valid_mask"] = np.ones(len(frames), bool)
        raw_rows = {f.source_index: i for i, f in enumerate(frames)}
        paired = np.full(len(frames), -1, dtype="<i8")
        official = np.zeros(len(frames), bool)
        for event_no, e in enumerate(index["events"]):
            src = e["source_index"][role]
            if src is not None and e["status"] != "unmatched":
                paired[raw_rows[src]] = event_no
                official[raw_rows[src]] = bool(e["window_no"])
        base["pair_index"] = paired
        base["official_mask"] = official
        for name in ("seq", "tx_us", "drops", "rssi", "invalid", "source_index"):
            base[name] = np.asarray(
                [getattr(f, name) for f in frames],
                dtype="<i4" if name == "rssi" else "<u4",
            )
        base["noise_available"] = [f.noise_floor is not None for f in frames]
        base["noise_floor"] = [
            f.noise_floor if f.noise_floor is not None else np.nan for f in frames
        ]
        val = output[role]
        single = spec["recipe"]["strategy"] != "sequence"
        if spec["layout"] == "independent":
            row = number * len(roles) + di
            location = (row,)
            dest = (row,)
        else:
            location = (cell["row"], cell["column"], di)
            dest = location[:2]
        if not single:
            dest += (slice(0, len(val)),)
        if spec["layout"] != "independent" and len(roles) > 1:
            dest += (di,)
        data["cfr"][dest] = val[0] if single else val
        data["valid_mask"][dest] = True
        data["tone_mask"][dest] = True
        table = capture["events"]
        offset = len(table)
        contributions = [events[j] for j in choice["indices"]]
        table.resize(offset + len(contributions), axis=0)
        table[offset:] = np.array(
            [
                (
                    location[0],
                    cell["column"],
                    spec["roles"].index(role),
                    0 if single else no,
                    e["source_index"][role],
                    e["seq"],
                    e["tx_us"],
                    weight,
                )
                for no, (e, weight) in enumerate(
                    zip(contributions, choice["weights"], strict=True)
                )
            ],
            dtype=table.dtype,
        )
        capture["sources"][location] = encode(
            {
                **cell,
                "direction": group["config"].get("direction", "DL"),
                "tx_device_id": actual.get("tx_device_id"),
                "acquisition_mode": "paired"
                if len(actual.get("rx", [])) > 1
                else "single",
                "rx_device_id": item.get("device_id"),
                "role": role,
                "item": item,
                "arrival": arrival,
                "session_id": manifest["run"]["session_id"],
                "contributors": [
                    events[j]["source_index"][role] for j in choice["indices"]
                ],
                "weights": choice["weights"],
                "raw_rows": [raw_rows[e["source_index"][role]] for e in contributions],
                "event_offset": offset,
            }
        )


def export(store, path, snapshot, meta, progress):
    spec = snapshot["spec"]
    require(
        template_digest(spec, snapshot) == snapshot["template_digest"],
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
        f["scene/descriptor"] = encode(snapshot["scene"])
        f["manifest/descriptor"] = encode(snapshot)
        f["processing"]["recipe"] = encode(spec["recipe"])
        f["processing"].attrs["version"] = processing.VERSION
        if snapshot["template_digest"]:
            desc = references(snapshot)
            require(
                desc["sha256"] == snapshot["template_digest"],
                409,
                "SOURCE_CHANGED",
                "模板已更新",
            )
            f["processing"].attrs["template_digest"] = desc["sha256"]
            f["processing"]["calibration"] = encode(dict(**desc, enabled=True))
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
                (
                    (spec["recipe"]["last"] or c["target_count"])
                    - spec["recipe"]["first"]
                    + 1
                    if spec["recipe"]["strategy"] == "sequence"
                    else 1
                )
                * len(c.get("roles", spec["roles"]))
                for c in g["cells"]
            )
            mask = d["valid_mask"]
            if (
                mask.size
                and sum(np.count_nonzero(mask[s]) for s in mask.iter_chunks())
                != expected
            ):
                raise ValueError("输出有效掩码不一致")
    verify_boundaries(store, path, snapshot)
    require(
        template_digest(spec, snapshot) == snapshot["template_digest"],
        409,
        "SOURCE_CHANGED",
        "写入期间模板已变更",
    )


def verify_boundaries(store, path, snapshot):
    from .reader import Slice, describe, read_slice

    meta = describe(path)
    spec = snapshot["spec"]
    for gid, g in snapshot["groups"].items():
        n = len(g["cells"])
        if not n:
            continue
        for i in sorted({0, n - 1, int(sha256(gid.encode()).hexdigest(), 16) % n}):
            c = g["cells"][i]
            _, v, _, _ = extract(store, g, c, spec)
            output = v[6]
            roles = c.get("roles", spec["roles"])
            for ri, role in enumerate(roles):
                idx = {
                    "sample": c["row"],
                    "bs" if "bs" in g["axes"] else "tx": c["column"],
                }
                if spec["layout"] == "independent":
                    idx = {"link": i * len(roles) + ri}
                elif len(roles) > 1:
                    idx["role"] = ri
                last = len(output[role]) - 1
                if "snapshot" in g["axes"]:
                    idx["snapshot"] = last
                point = read_slice(
                    path, meta, Slice(group_id=gid, signal="processed", indices=idx)
                )
                p = point["provenance"]
                if (
                    p["package_id"] != c["package_id"]
                    or p["role"] != role
                    or not all(point["valid_mask"])
                    or not np.array_equal(
                        output[role][last],
                        np.array(point["real"]) + 1j * np.array(point["imag"]),
                    )
                ):
                    raise ValueError("回读值与源包不符 · " + c["package_id"])
