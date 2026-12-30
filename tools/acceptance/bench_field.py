"""Read-only Q01 release or single-point F01 copy verification against a restored Hub."""

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from contextlib import closing, nullcontext
from itertools import groupby, pairwise
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from csi_lab import analysis, calibration, frames, hdf, reader
from csi_lab.http import Problem
from csi_lab.matrix import radio_key
from csi_lab.store import digest, encode, one, rows

CONFIGS = {(ch, mode) for ch in (1, 6, 11) for mode in (1, 4)}
PHONE = {(11, 4)}
TARGET = 100


def check(ok, why):
    if not ok:
        raise ValueError(why)


def candidates(cx):
    return {
        "queues": rows(
            cx,
            """SELECT q.queue_id, q.state, count(DISTINCT v.visit_id) visits,
                    count(l.line_id) lines FROM queue q
                    JOIN queue_visit v USING(queue_id) JOIN queue_line l USING(visit_id,queue_id)
                    GROUP BY q.queue_id ORDER BY q.created_at DESC""",
        ),
        "releases": rows(
            cx,
            """SELECT r.release_id, w.state, r.completeness, w.total
                    FROM visible_release r JOIN work w USING(work_id)
                    ORDER BY r.created_at DESC""",
        ),
    }


def identify(options, key, prefix):
    ids = [v[key] for v in options if v[key].startswith(prefix)]
    check(prefix and len(ids) == 1, f"{key} 未找到或不唯一，请用 --list 核对")
    return ids[0]


def rehearsal_lines(cx, store, records, report):
    """Keep rejected packages separate from attempts interrupted before trigger."""
    selected = []
    for _, attempts in groupby(records, key=lambda r: r["line_id"]):
        history = list(attempts)
        for old, new in pairwise(history):
            if old["package_id"] is not None:
                continue
            # visible_package alone would hide a recycled recording.
            check(
                old["failure"]
                == old["run_failure"]
                == old["session_fault"]
                == "QUEUE_CHANGED"
                and old["run_state"] == "interrupted"
                and old["session_state"] == "faulted"
                and old["config"] == new["config"]
                and old["placement"] == new["placement"]
                and old["ended_at"] <= new["started_at"]
                and not one(cx, "SELECT 1 FROM package WHERE run_id=?", old["run_id"]),
                f"第 {old['visit']} 站第 {old['ordinal']} 组中断记录不符",
            )
            report["interrupted"].append(
                {
                    "visit": old["visit"],
                    "ordinal": old["ordinal"],
                    "run_id": old["run_id"],
                    "failure": old["failure"],
                    "next_run_id": new["run_id"],
                }
            )
        check(history[-1]["package_id"], "最后一次录制未产生 Package")
        history = [r for r in history if r["package_id"] is not None]
        selected.append(history[-1])
        for old, new in pairwise(history):
            pid = old["package_id"]
            decision = one(
                cx,
                "SELECT * FROM review WHERE package_id=? ORDER BY revision_no DESC",
                pid,
            )
            check(
                old["stage"] == "sealed"
                and not old["failure"]
                and old["run_state"] == "completed"
                and old["status"] == "rejected"
                and new["previous_package_id"] == pid
                and old["config"] == new["config"]
                and old["placement"] == new["placement"]
                and decision
                and decision["decision"] == "rejected"
                and decision["reason"].strip()
                and old["ended_at"] <= decision["created_at"] <= new["started_at"],
                f"第 {old['visit']} 站第 {old['ordinal']} 组复采链不符",
            )
            pkg, manifest, _, lanes = analysis.source(store, cx, pid)
            check(
                manifest["run"]["run_id"] == old["run_id"]
                and manifest["session"]["session_id"] == old["session_id"]
                and len(pkg["items"]) == 2
                and set(lanes) == {"A", "B"}
                and all(
                    len(lanes[i["role"]]) == i["record_count"] for i in pkg["items"]
                ),
                f"拒收原始档案不符 · {pid}",
            )
            report["rejected"].append(
                {
                    "visit": old["visit"],
                    "ordinal": old["ordinal"],
                    "package_id": pid,
                    "reason": decision["reason"],
                    "next_package_id": new["package_id"],
                }
            )
    return selected


def itinerary(cx, qid, points, *, required=CONFIGS, rehearsal=None, store=None):
    size = len(required)
    q = one(cx, "SELECT state,scope,job_id FROM queue WHERE queue_id=?", qid)
    check(q["state"] == "completed", "队列未完成")
    review = json.loads(q["scope"])["review"]
    actions = Counter(
        r[0]
        for r in cx.execute(
            "SELECT action FROM audit WHERE entity_id=? AND result='ok'", (qid,)
        )
    )
    starts, submissions = actions["queue.started"], actions["queue.reviewed"]
    check(review in {"each", "visit"}, "审核模式不符")
    if rehearsal is None:
        check(
            starts == points
            and submissions == points * (size if review == "each" else 1),
            "到位或审核次数不符",
        )
    records = rows(
        cx,
        """
        SELECT v.ordinal visit, v.setup, l.ordinal, l.state, l.station_id, l.task_id,
               l.line_id,a.started_at,a.ended_at,p.previous_package_id,
               r.failure run_failure, s.fault session_fault, s.state session_state,
               l.plan_version_id, a.placement, a.run_id, a.session_id, a.stage, a.failure,
               r.arrival, r.target_count, r.state run_state, s.config, p.package_id, p.status
        FROM queue_visit v JOIN queue_line l USING(queue_id,visit_id)
        LEFT JOIN queue_attempt a USING(line_id)
        LEFT JOIN visible_run r ON r.run_id=a.run_id AND r.session_id=a.session_id
             AND r.station_id=l.station_id AND r.plan_version_id=l.plan_version_id
        LEFT JOIN session s ON s.session_id=a.session_id AND s.task_id=l.task_id
        LEFT JOIN visible_package p ON p.run_id=r.run_id
        WHERE v.queue_id=? ORDER BY v.ordinal,l.ordinal,a.started_at""",
        qid,
    )
    if rehearsal is not None:
        rehearsal.update(
            starts=starts, review_submissions=submissions, rejected=[], interrupted=[]
        )
        attempts = len(records)
        records = rehearsal_lines(cx, store, records, rehearsal)
        aborted = len(rehearsal["interrupted"])
        sealed = attempts - aborted
        check(
            points + aborted <= starts <= points + aborted + len(rehearsal["rejected"])
            and (
                submissions == sealed
                if review == "each"
                else starts - aborted <= submissions <= sealed
            ),
            "演练启动或审核次数不符",
        )
    check(
        len(records) == size * points
        and len({r["station_id"] for r in records}) == size * points,
        f"本用例要求每站 {size} 组，每组恰好一次录制，复采需单独核查",
    )
    fixed, devices, tasks, positions, coords, expected = (
        set(),
        set(),
        set(),
        set(),
        set(),
        {},
    )
    for i in range(points):
        batch = records[i * size : (i + 1) * size]
        check(
            {r["visit"] for r in batch} == {i + 1}
            and len({r["placement"] for r in batch})
            == len({r["arrival"] for r in batch})
            == 1,
            f"到访 {i + 1} 站次错位或布置不一致",
        )
        setup = {p["role"]: p for p in json.loads(batch[0]["setup"])["points"]}
        check(
            set(setup) == {"tx", "A", "B"}
            and setup["A"]["movement"] == "fixed"
            and setup["B"]["movement"] == "moving",
            "需要固定 Tx、固定 A、移动 B",
        )
        devices.add(tuple(setup[r]["device_id"] for r in ("tx", "A", "B")))
        arrival = json.loads(batch[0]["arrival"]) if batch[0]["arrival"] else {}
        check(arrival.get("confirmed"), f"到访 {i + 1} 无有效确认")
        sites = {"tx": arrival["tx"], **{p["role"]: p for p in arrival["rx"]}}
        for role, site in sites.items():
            check(
                site.get("tx_site_id", site.get("location_id"))
                == setup[role]["point_id"]
                and site["planned_xyz_m"] == setup[role]["xyz_m"],
                "到位记录与计划点不符",
            )
        fixed.add(
            tuple((setup[r]["point_id"], tuple(sites[r]["xyz_m"])) for r in ("tx", "A"))
        )
        positions.add(setup["B"]["point_id"])
        coords.add(tuple(sites["B"]["xyz_m"]))
        configs = set()
        for r in batch:
            check(
                r["state"] == r["status"] == "accepted"
                and r["run_state"] == "completed"
                and r["stage"] == "sealed"
                and not r["failure"]
                and r["target_count"] == TARGET
                and r["config"],
                f"到访 {i + 1} 第 {r['ordinal']} 组无完整通过记录",
            )
            cfg = json.loads(r["config"])
            key = cfg["channel"], cfg["mode_id"]
            check(
                cfg["bandwidth_hz"] == 20_000_000 and cfg["ltf"] == "auto",
                "需 20 MHz 自动 LTF",
            )
            configs.add(key)
            tasks.add((key, r["task_id"], r["plan_version_id"]))
            expected[r["package_id"]] = {
                **r,
                "job_id": q["job_id"],
                "sites": sites,
                "setup": setup,
            }
        check(configs == required, f"到访 {i + 1} 缺少预定频率或制式")
    check(
        len(fixed) == len(devices) == 1
        and len(tasks) == size
        and len(coords) == len(positions) == points
        and len(expected) == size * points,
        "固定布置、收发机、任务版本或移动点数不符",
    )
    return expected, review


def reference_axis(cfg):
    # Independent of the publisher's processing.axis / decode. Only the two
    # 20 MHz automatic-LTF formats in the acceptance plan are supported.
    edge, first, spacing, fmt = {4: (122, 2, 78125, 4), 1: (28, 1, 312500, 2)}[
        cfg["mode_id"]
    ]
    check(
        cfg["length"] == 2 * (2 * edge + 1) and cfg["fmt"] == fmt, "CSI 格式或长度不符"
    )
    k = np.r_[np.arange(-edge, -first + 1), np.arange(first, edge + 1)]
    return k, (2407 + 5 * cfg["channel"]) * 1_000_000 + k * spacing


def lane_check(raw, data, table, src, lane, index, cfg, row, di, counts):
    role = "AB"[di]
    excluded = {e["source_index"] for e in index["excluded"][role]}
    valid = [frame for frame in lane if frame.source_index not in excluded]
    src_rows = {v.source_index: i for i, v in enumerate(valid)}
    pairs = np.full(len(valid), -1)
    official = np.zeros(len(valid), bool)
    picked = []
    for no, e in enumerate(index["events"]):
        idx = e["source_index"][role]
        if idx is not None and e["status"] != "unmatched":
            pairs[src_rows[idx]] = no
            if e["window_no"]:
                official[src_rows[idx]] = True
                picked.append(idx)
    chosen = [src_rows[i] for i in picked]
    check(
        raw.attrs["role"] == role
        and raw["valid_mask"][:].all()
        and np.array_equal(raw["pair_index"][:], pairs)
        and np.array_equal(raw["official_mask"][:], official),
        f"{role} 正式窗口或配对行不符",
    )
    for name in ("seq", "tx_us", "source_index", "rssi", "invalid", "drops"):
        check(
            np.array_equal(raw[name][:], [getattr(f, name) for f in valid]),
            f"{role} 原始 {name} 不符",
        )
    k, _ = reference_axis(cfg)
    # The wire layout is signed Q, I. Ignore optional two-byte tail padding.
    columns = (k - k[0]) * 2
    octets = np.stack([np.frombuffer(v.qi, "i1", count=cfg["length"]) for v in valid])
    values = octets[:, columns + 1] + 1j * octets[:, columns]
    check(np.array_equal(raw["cfr_raw"][:], values), f"{role} 原始复数值不符")
    dest = (row, 0, slice(None), di)
    check(
        np.array_equal(data["cfr"][dest], values[chosen])
        and data["valid_mask"][dest].all()
        and data["tone_mask"][dest].all(),
        f"{role} 正式序列不符",
    )
    check(
        src["contributors"] == picked
        and src["raw_rows"] == chosen
        and src["weights"] == [1] * TARGET,
        f"{role} 贡献帧映射不符",
    )
    offset = src["event_offset"]
    expected = [
        (row, 0, di, i, idx, lane[idx].seq, lane[idx].tx_us, 1.0)
        for i, idx in enumerate(picked)
    ]
    check(
        offset >= 0 and table[offset : offset + TARGET].tolist() == expected,
        f"{role} 贡献帧事件不符",
    )
    counts.update(
        items=1,
        frames=len(lane),
        excluded=len(excluded),
        unmatched=int((pairs < 0).sum()),
    )


def window_stats(window, keys, counts):
    """Attribute missing sequence numbers only between the selected endpoints."""
    mask = (1 << 32) - 1
    start = window[0][0]
    span = ((window[-1][0] - start) & mask) + 1
    # Count observed keys instead of materializing a potentially huge range.
    a, b = [sum(((seq - start) & mask) < span for seq, _ in lane) for lane in keys]
    n = len(window)
    both_missing = span - (a + b - n)
    check(min(both_missing, a - n, b - n) >= 0, "正式窗口有效序号计数冲突")
    counts.update(
        contiguous_windows=int(span == n),
        window_missing_a_only=b - n,
        window_missing_b_only=a - n,
        window_missing_both=both_missing,
    )
    longest = max(((y[1] - x[1]) & mask for x, y in pairwise(window)), default=0)
    counts["max_window_gap_us"] = max(counts["max_window_gap_us"], longest)


def package_check(store, cx, f, g, cell, rec, counts):
    pid = cell["package_id"]
    row = cell["row"]
    cfg = json.loads(rec["config"])
    pkg, manifest, index, lanes = analysis.source(store, cx, pid)
    arc = f["packages"][pid]
    check(
        set(lanes) == {"A", "B"} and len(pkg["items"]) == 2 and len(arc["items"]) == 2,
        "缺少双路记录",
    )
    check(
        json.loads(arc["manifest"][()]) == manifest
        and not manifest["errors"]
        and manifest["run"]["run_id"] == rec["run_id"]
        and manifest["run"]["arrival"] == rec["arrival"]
        and manifest["session"]["session_id"] == rec["session_id"]
        and manifest["session"]["config"] == rec["config"]
        and cell["manifest_sha256"]
        == one(
            cx, "SELECT sha256 FROM asset WHERE asset_id=?", pkg["manifest_asset_id"]
        )["sha256"],
        "原始清单或会话不符",
    )
    decisions = rows(
        cx, "SELECT * FROM review WHERE package_id=? ORDER BY revision_no DESC", pid
    )
    review = json.loads(arc["review"][()])
    check(
        decisions
        and decisions[0]["review_id"] == cell["review_id"]
        and decisions[0]["decision"] == "accepted"
        and all(review[k] == v for k, v in decisions[0].items())
        and not cell["annotation_id"],
        "审核版本不符或存在事后修订，需人工复核",
    )
    devices = {d["role"]: d for d in manifest["devices"]}
    bindings = rows(
        cx, "SELECT * FROM session_device WHERE session_id=?", rec["session_id"]
    )
    check(
        len(manifest["devices"]) == len(bindings) == 3
        and set(devices) == set(rec["setup"])
        and devices == {d["role"]: d for d in bindings},
        "归档接法与会话设备绑定不符",
    )
    for role, d in devices.items():
        mapping = json.loads(d["mapping"])
        info = mapping.get("info") or {}
        planned = rec["setup"][role]
        check(
            d["device_id"] == planned["device_id"]
            and all(
                mapping[k] == d[k]
                for k in ("node_id", "node_instance_id", "device_id", "path")
            )
            and (
                not planned.get("physical_id")
                or info.get("physical_id") == planned["physical_id"]
            ),
            f"{role} 收发机身份或接法与到访记录不符",
        )
        counts["verified_links"] += 1
        if (
            info.get("boot_id") == "simulation"
            or info.get("build_id") == "mock"
            or str(mapping.get("port")).startswith("SIM")
        ):
            counts["simulated_links"] += 1
    rebuilt = frames.index_events(
        lanes,
        target=TARGET,
        **{k: cfg[k] for k in ("channel", "secondary", "fmt", "length")},
    )
    check(
        rebuilt == index == json.loads(arc["events"][()])
        and index["selected"] == TARGET
        and index["matched"] == pkg["matched"],
        "从实收帧重建的配对事件不符",
    )
    # Recompute the intersection separately from the Hub's matching algorithm.
    # Sequence numbers wrap at 2^32 within a single short recording.
    keys = []
    for role in ("A", "B"):
        excluded = {e["source_index"] for e in index["excluded"][role]}
        keys.append(
            {(v.seq, v.tx_us) for v in lanes[role] if v.source_index not in excluded}
        )
    common = keys[0] & keys[1]
    seqs = [k[0] for k in common]
    wraps = bool(seqs) and max(seqs) - min(seqs) >= 1 << 31
    ordered = sorted(
        common, key=lambda k: (k[0] + (1 << 31 if wraps else 0)) % (1 << 32)
    )
    window = [(e["seq"], e["tx_us"]) for e in index["events"] if e["window_no"]]
    check(
        len(common) == index["matched"]
        and len(window) == TARGET
        and window == ordered[:TARGET],
        "双路公共发射序列与正式窗口不一致",
    )
    window_stats(window, keys, counts)
    counts.update(
        packages=1, official_pairs=TARGET, extra_pairs=index["matched"] - TARGET
    )
    for di, item in enumerate(pkg["items"]):
        role = "AB"[di]
        iid = item["item_id"]
        src = json.loads(g["capture/sources"][row, 0, di])
        check(
            all(src[k] == v for k, v in cell.items())
            and src["role"] == item["role"] == role
            and src["arrival"] == json.loads(rec["arrival"])
            and src["session_id"] == rec["session_id"]
            and all(
                src["item"][k] == v
                for k, v in item.items()
                if k not in ("version", "note")
            )
            and item["placement"] == rec["sites"][role]
            and item["device_id"] == devices[role]["device_id"]
            and len(lanes[role]) == item["record_count"],
            f"{role} 来源或位置不符",
        )
        lane_check(
            arc["items"][iid],
            g["dataset"],
            g["capture/events"],
            src,
            lanes[role],
            index,
            cfg,
            row,
            di,
            counts,
        )


def check_topology(g, group, cell, rec):
    # The axes describe the plan. Measured positions are checked separately
    # against the arrival record in capture/sources, including fixed role A.
    row = cell["row"]
    top = g["topology"]
    check(
        cell["round_no"] == 1
        and group["rounds"][row] == [cell["location_id"], 1]
        and top["round_no"][row] == 1
        and top["round_ids"].asstr()[row] == "1",
        "复测轮次与计划不符",
    )
    for axis, role, idx, key in (("tx", "tx", 0, "tx"), ("rx", "B", row, "targets")):
        planned = rec["setup"][role]
        point = group[key][planned["point_id"]]
        xyz = [point[k] for k in "xyz"]
        check(
            top[axis + "_labels"].asstr()[idx] == point["code"] == planned["code"]
            and xyz == planned["xyz_m"]
            and np.array_equal(top[axis + "_positions_m"][idx], xyz),
            f"{role} 拓扑标签或计划坐标不符",
        )


def compare(store, cx, f, release, expected, points):
    snap = json.loads(f["manifest/descriptor"][()])
    required = CONFIGS if release is not None else PHONE
    spec = snap["spec"]
    recipe = spec["recipe"]
    check(
        f["meta/contract_name"].asstr()[()] == hdf.CONTRACT
        and f["meta/validation_hash"].asstr()[()] == digest(encode(snap))
        and (
            release is None
            or (
                f["meta/release_id"].asstr()[()] == release["release_id"]
                and snap == json.loads(release["snapshot"])
            )
        ),
        "发布文件与冻结快照不符",
    )
    check(
        spec["layout"] == "by_rx_tx"
        and spec["target_role"] == "B"
        and spec["roles"] == ["A", "B"]
        and recipe["strategy"] == "sequence"
        and recipe["first"] == 1
        and recipe["last"] in (None, TARGET)
        and not any(recipe["processing"].values()),
        "请选择以 B 为目标、A/B 双路、关闭处理的完整序列",
    )
    check(
        set(f["packages"]) == set(expected)
        and len(f["groups"]) == len(required)
        and set(f["groups"]) == set(snap["groups"]),
        "发布范围与队列不符",
    )
    counts = Counter(simulated_links=0)
    seen = set()
    configs = set()
    for gid, group in snap["groups"].items():
        g = f["groups"][gid]
        radio = group["config"]
        configs.add((radio["channel"], radio["mode_id"]))
        k, hz = reference_axis(radio)
        check(
            json.loads(g["radio"][()]) == radio
            and np.array_equal(g["frequency/subcarrier_indices"][:], k)
            and np.array_equal(g["frequency/frequencies_hz"][:], hz),
            "信号组频率不符",
        )
        check(
            g["dataset/cfr"].shape == (points, 1, TARGET, 2, len(k))
            and json.loads(g["dataset"].attrs["index_order"])
            == group["axes"]
            == ["sample", "tx", "snapshot", "role", "subcarrier"]
            and g["dataset"].attrs["layout"] == spec["layout"]
            and not g["dataset"].attrs["coherent"]
            and g["dataset"].attrs["tx_time_multiplexed"]
            and g["topology/tx_positions_m"].shape == (1, 3)
            and g["topology/rx_positions_m"].shape == (points, 3)
            and len(g["capture/events"]) == points * 2 * TARGET
            and g["capture/sources"].shape == (points, 1, 2)
            and list(g["topology/roles"].asstr()[:]) == ["A", "B"]
            and sorted(c["row"] for c in group["cells"]) == list(range(points)),
            "组维度或行号不符",
        )
        locations = set()
        for cell in group["cells"]:
            pid = cell["package_id"]
            check(pid in expected and pid not in seen, "来源丢失或重复")
            seen.add(pid)
            r = expected[pid]
            row = cell["row"]
            locations.add(cell["location_id"])
            check(
                cell["column"] == 0
                and all(
                    cell[k] == r[k]
                    for k in ("job_id", "task_id", "station_id", "plan_version_id")
                )
                and radio == radio_key(json.loads(r["config"]))
                and cell["location_id"]
                == r["sites"]["B"]["location_id"]
                == g["topology/location_ids"].asstr()[row]
                and cell["tx_site_id"]
                == r["sites"]["tx"]["tx_site_id"]
                == g["topology/tx_site_ids"].asstr()[0],
                f"配置、点位或归属不符 · {pid}",
            )
            try:
                check_topology(g, group, cell, r)
                package_check(store, cx, f, g, cell, r, counts)
            except (KeyError, IndexError, ValueError) as exc:
                raise ValueError(
                    f"到访 {r['visit']} 第 {r['ordinal']} 组 · {pid} · {exc}"
                ) from exc
        check(len(locations) == points, "同一信号组有重复位置")
    check(configs == required and seen == set(expected), "信号组或 Package 覆盖不全")
    return counts


def template_check(store, cx, f):
    """Re-export the verified selection to a temporary H5 under the same read transaction."""
    snap = json.loads(f["manifest/descriptor"][()])
    spec = snap["spec"]
    spec["recipe"]["processing"]["template"] = True
    snap["template_digest"] = hdf.template_digest(spec)
    (gid,) = snap["groups"]
    (cell,) = snap["groups"][gid]["cells"]
    row, col = cell["row"], cell["column"]
    source = f["groups/" + gid]
    original = source["dataset/cfr"][row, col].astype(np.complex128)
    check(original.shape == (TARGET, 2, 242), "单点双路维度不符")
    # Reconstruct the negative rotation from degrees, independent of the
    # exporter's complex coefficients and of the H5 reader.
    k, deg = np.loadtxt(
        calibration.FILE, delimiter=",", skiprows=1, usecols=(0, 2), unpack=True
    )
    check(
        np.array_equal(source["frequency/subcarrier_indices"][:], k), "模板频点顺序不符"
    )
    factor = np.exp(-1j * np.deg2rad(deg))
    rows_read = 0
    with tempfile.TemporaryDirectory(prefix="csi-c01-") as folder:
        path = Path(folder) / "verification.h5"
        hdf.export(
            SimpleNamespace(root=store.root, transaction=lambda: nullcontext(cx)),
            path,
            snap,
            {
                "completeness": "partial",
                "note": "C01 单点核验",
                "verification_only": 1,
                "validation_hash": digest(encode(snap)),
            },
            lambda _: None,
        )
        meta = reader.describe(path, external=True)
        check(
            meta["calibration"]["sha256"] == snap["template_digest"], "模板摘要不一致"
        )
        output = np.empty_like(original)

        def values(role, signal, axis, begin, end, enabled=False):
            data = reader.read_slice(
                path,
                meta,
                reader.Slice(
                    group_id=gid,
                    signal=signal,
                    indices={"sample": row, "tx": col, "role": role},
                    ranges={axis: [begin, end]},
                    processing={"template": enabled},
                ),
            )
            check(all(data["tone_mask"]), "校准副本存在无效值")
            return (np.array(data["real"]) + 1j * np.array(data["imag"])).reshape(
                end - begin, 242
            )

        for role in range(2):
            output[:, role] = values(role, "processed", "snapshot", 0, TARGET)
            item = json.loads(source["capture/sources"][row, col, role])["item"][
                "item_id"
            ]
            samples = f[f"packages/{cell['package_id']}/items/{item}/cfr_raw"]
            for start in range(0, len(samples), TARGET):
                end = min(start + TARGET, len(samples))
                z = samples[start:end]
                check(
                    np.array_equal(values(role, "raw", "event", start, end), z),
                    "原始包被改变",
                )
                check(
                    np.allclose(
                        values(role, "raw", "event", start, end, True),
                        z * factor,
                        rtol=3e-7,
                        atol=1e-6,
                    ),
                    "原始包模板预览与 CSV 不一致",
                )
                rows_read += len(z)
    check(
        np.allclose(output, original * factor, rtol=3e-7, atol=1e-6),
        "正式窗口模板补偿不符",
    )
    inverse = output * factor.conj()
    check(np.allclose(inverse, original, rtol=3e-7, atol=1e-6), "补偿不可逆")
    before = original[:, 0] * original[:, 1].conj()
    after = output[:, 0] * output[:, 1].conj()
    valid = before != 0
    check(valid.any() and (after[valid] != 0).all(), "无有效双路相位差")
    drift = np.max(abs(np.angle(after[valid] * before[valid].conj(), deg=True)))
    check(drift < 1e-4, "双路相位差改变")
    return {
        "template_sha256": snap["template_digest"],
        "raw_frames": rows_read,
        "official_complex_values": output.size,
        "phase_comparisons": int(valid.sum()),
        "max_phase_error_deg": float(drift),
        "max_inverse_error": float(abs(inverse - original).max()),
        "max_amplitude_error": float(abs(abs(output) - abs(original)).max()),
    }


def phone_check(store, cx, qid, path, sha256, check_template=False):
    expected, review = itinerary(cx, qid, 1, required=PHONE)
    (rec,) = expected.values()
    check(
        review == "each" and json.loads(rec["config"])["period_us"] == 10000,
        "单点用例要求逐组审核、10 ms 间隔",
    )
    with path.open("rb") as src:
        sha = hashlib.file_digest(src, "sha256").hexdigest()
        check(sha == sha256.lower(), "验收副本摘要不符")
    meta = reader.describe(path, external=True)
    check(meta["source_kind"] == "measurement", "需要实采格式的验收副本")
    with h5py.File(path, "r") as f:
        counts = compare(store, cx, f, None, expected, 1)
        audit = template_check(store, cx, f) if check_template else None
    return dict(
        queue_id=qid,
        review=review,
        visits=1,
        sha256=sha,
        scope="F01 单点链路副本，未核验正式发布或现场移动"
        + (" · 模拟板数据" if counts["simulated_links"] else ""),
        **counts,
        **({"calibration": audit} if audit else {}),
    )


def run(
    root,
    queue=None,
    release=None,
    *,
    points=17,
    phone_copy=None,
    sha256=None,
    check_template=False,
    rehearsal=False,
):
    check(
        not rehearsal or (queue and release and not phone_copy and not sha256),
        "工位演练需要队列及发布编号",
    )
    check(not check_template or phone_copy is not None, "模板复验需要单点副本")
    phone = phone_copy is not None or sha256 is not None
    if phone:
        check(
            queue and phone_copy and sha256 and release is None,
            "单点核对需要队列、副本和摘要，请勿混用发布编号",
        )
    store = SimpleNamespace(root=Path(root).resolve())
    uri = (store.root / "lab.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as cx:
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA query_only=ON")
        cx.execute("BEGIN")
        options = candidates(cx)
        if queue is release is None:
            return options
        qid = identify(options["queues"], "queue_id", queue or "")
        if phone:
            return phone_check(store, cx, qid, Path(phone_copy), sha256, check_template)
        rid = identify(options["releases"], "release_id", release or "")
        report = {} if rehearsal else None
        expected, review = itinerary(cx, qid, points, rehearsal=report, store=store)
        rel = one(
            cx,
            """SELECT r.* FROM visible_release r JOIN work w USING(work_id)
            WHERE r.release_id=? AND w.state='ready' AND r.completeness='complete'""",
            rid,
        )
        check(rel, "未找到完整发布")
        path = (store.root / "exports" / (rid + ".h5")).resolve()
        check(
            path.parent == store.root / "exports"
            and path.stat().st_size == rel["size_bytes"],
            "发布路径或长度不符",
        )
        with path.open("rb") as src:
            sha = hashlib.file_digest(src, "sha256").hexdigest()
            check(sha == rel["sha256"], "H5 文件摘要不符")
        with h5py.File(path, "r") as f:
            counts = compare(store, cx, f, rel, expected, points)
        result = dict(
            queue_id=qid,
            release_id=rid,
            review=review,
            visits=points,
            scope="模拟板数据"
            if counts["simulated_links"]
            else "仅档案一致性，实板与移动需现场确认",
            sha256=sha,
            **counts,
        )
        if rehearsal:
            result.update(scope="工位演练，示意坐标，不计入现场验收", rehearsal=report)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--queue")
    parser.add_argument("--release")
    parser.add_argument(
        "--rehearsal", action="store_true", help="工位演练，单独核对拒收后复采的历史"
    )
    parser.add_argument(
        "--phone-copy", type=Path, help="仅核对 F01 单点 CH11 HE SU 验收副本"
    )
    parser.add_argument("--sha256", help="独立记录的单点副本 SHA-256")
    parser.add_argument(
        "--check-template",
        action="store_true",
        help="在临时 H5 上核对 COM13 单点补偿与双路相位差",
    )
    args = parser.parse_args()
    if args.list:
        if any(
            (
                args.queue,
                args.release,
                args.phone_copy,
                args.sha256,
                args.check_template,
                args.rehearsal,
            )
        ):
            parser.error("--list 不能与核对参数混用")
    elif not args.queue or not (args.release or args.phone_copy):
        parser.error(
            "请指定 --list，或 --queue 配合 --release 或 --phone-copy 和 --sha256"
        )
    try:
        print(
            json.dumps(
                run(
                    args.root,
                    args.queue,
                    args.release,
                    phone_copy=args.phone_copy,
                    sha256=args.sha256,
                    check_template=args.check_template,
                    rehearsal=args.rehearsal,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    except Problem as exc:
        parser.error(exc.error["message"])
    except (ValueError, KeyError, IndexError, TypeError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
