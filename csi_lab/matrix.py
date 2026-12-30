"""Explicit assignment of approved package revisions to physical UE positions and BS columns."""

import json
from collections import Counter
from typing import Literal

from pydantic import Field

from . import calibration
from .http import Body, Label, find, require
from .processing import Recipe, axis
from .radio import legs, runtime_radio
from .store import digest, encode, rows


class Scope(Body):
    scene_version_id: Label
    name: Label
    plan_version_ids: list[Label] = Field(min_length=1)
    location_ids: list[Label] = Field(default_factory=list)
    target_role: Label
    roles: list[Label] = Field(min_length=1, max_length=2)
    layout: Literal["by_rx_tx", "independent"] = "by_rx_tx"
    recipe: Recipe = Field(default_factory=Recipe)


class Pick(Body):
    package_id: Label
    round_no: int = Field(default=1, ge=1)


class Choose(Body):
    mode: Literal["manual", "latest", "all"] = "manual"
    picks: list[Pick] = Field(default_factory=list)
    preview_hash: str | None = None


def definition(cx, key):
    d = find(cx, "dataset", key)
    d["spec"] = json.loads(d["spec"])
    return d


def unique(seq):
    return len(set(seq)) == len(seq)


def radio_key(cfg):
    return {
        k: v
        for k, v in {"direction": "DL", **cfg}.items()
        if k not in {"rx", "tx_device_id", "tx_path", "planned_limit", "leg"}
    }


def scene_axes(axes):
    return [{"sample": "ue", "tx": "bs"}.get(a, a) for a in axes]


def scope(cx, spec):
    require(
        spec.target_role in spec.roles
        and unique(spec.roles)
        and unique(spec.plan_version_ids)
        and unique(spec.location_ids),
        422,
        "BAD_SCOPE",
        "目标路需入选，各列表不可重复",
    )
    scene = find(cx, "scene_version", spec.scene_version_id)
    groups = {}
    stations = {}
    locs = set(spec.location_ids)
    found = set()
    for plan in spec.plan_version_ids:
        pv = find(cx, "plan_version", plan)
        task = find(cx, "task", pv["task_id"])
        require(task["kind"] == "csi", 422, "WRONG_KIND", "CSI 数据集不能包含 IQ 计划")
        job = find(cx, "job", task["job_id"])
        require(
            job["scene_version_id"] == scene["scene_version_id"]
            and task["active_plan_version_id"] == plan,
            409,
            "PLAN_CHANGED",
            "计划已变更或不属于指定场景",
        )
        cfg = json.loads(task["radio"])
        require(
            set(spec.roles) <= {d["role"] for d in cfg["rx"]},
            422,
            "BAD_ROLE",
            "所选任务缺少指定角色",
        )
        bs = find(cx, "tx_site", task["tx_site_id"])
        for leg in legs(cfg):
            uplink = leg.startswith("UL:")
            role = leg[3:] if uplink else spec.target_role
            if role not in spec.roles:
                continue
            radio_cfg = runtime_radio(cfg, leg)
            if spec.recipe.processing.template:
                actual, tx = calibration.task_config(cx, task, leg)
                calibration.checked(actual, tx, label=task["name"])
            radio = radio_key(radio_cfg)
            group_id = digest(encode(radio))[:20]
            for row in rows(
                cx,
                """SELECT p.station_id,p.ordinal,p.required,s.skip_reason,l.* FROM plan_station p
                JOIN visible_station s USING(station_id) JOIN station_rx r USING(plan_version_id,station_id)
                JOIN visible_location l USING(location_id) WHERE p.plan_version_id=? AND r.role=? ORDER BY p.ordinal""",
                plan,
                role,
            ):
                loc = row["location_id"]
                if locs and loc not in locs:
                    continue
                found.add(loc)
                group = groups.setdefault(
                    group_id, {"config": radio, "tx": {}, "targets": {}}
                )
                group["tx"][bs["tx_site_id"]] = bs
                # One DL recording can contain both UEs. UL recordings are
                # independent sources even if made at the same station.
                sid = row["station_id"]
                key = slot(sid, leg)
                stations[key] = {
                    **(
                        {"template_family": calibration.family(tx)}
                        if spec.recipe.processing.template
                        else {}
                    ),
                    "station_id": sid,
                    "slot_key": key,
                    "leg": leg,
                    "direction": radio["direction"],
                    "roles": [role] if uplink else spec.roles,
                    "group_id": group_id,
                    "tx_site_id": bs["tx_site_id"],
                    "tx": bs["code"],
                    "plan_version_id": plan,
                    "task_id": task["task_id"],
                    "job_id": job["job_id"],
                    "location_id": loc,
                    "code": row["code"],
                    "required": bool(row["required"]),
                    "ordinal": row["ordinal"],
                    "skip_reason": row["skip_reason"],
                }
                group["targets"][loc] = {
                    k: row[k]
                    for k in ("location_id", "code", "x", "y", "z", "reference")
                }
    require(
        stations and locs <= found,
        422,
        "BAD_SCOPE",
        "范围内无目标点或目标点不属于所选计划",
    )
    return {
        "scene": scene,
        "groups": groups,
        "stations": stations,
        "spec": spec.model_dump(),
    }


def slot(station_id, leg):
    return station_id if leg == "DL" else f"{station_id}/{leg}"


def candidates(cx, base):
    records = rows(
        cx,
        """SELECT p.package_id,p.status,p.triggered_at,p.version,r.station_id,r.target_count,
        r.leg,
        p.note package_note, (SELECT json_group_object(role,note) FROM visible_item i WHERE i.package_id=p.package_id) item_notes,
        v.review_id,a.sha256 AS manifest_sha256,
        (SELECT max(annotation_id) FROM annotation WHERE package_id=p.package_id) annotation_id
        FROM visible_package p JOIN visible_run r USING(run_id)
        JOIN visible_station s USING(station_id) JOIN visible_task t USING(task_id) JOIN visible_job j USING(job_id)
        LEFT JOIN review v ON v.package_id=p.package_id AND v.revision_no=(SELECT max(revision_no) FROM review WHERE package_id=p.package_id)
        LEFT JOIN asset a ON a.asset_id=p.manifest_asset_id
        WHERE j.scene_version_id=? ORDER BY p.package_id DESC""",
        base["scene"]["scene_version_id"],
    )
    return {
        r["package_id"]: {
            **r,
            "item_notes": json.loads(r["item_notes"]),
            **base["stations"][key],
        }
        for r in records
        if (key := slot(r["station_id"], r["leg"])) in base["stations"]
    }


def pick(base, choices, req):
    selected = {}
    seen = set()
    ordinal = Counter()
    accepted = [r for r in choices.values() if r["status"] == "accepted"]
    if req.mode == "manual":
        for p in req.picks:
            record = choices.get(p.package_id)
            require(
                record
                and record["status"] == "accepted"
                and p.package_id not in selected,
                409,
                "BAD_SELECTION",
                "来源未通过、重复或不在范围内",
            )
            selected[p.package_id] = (record["review_id"], p.round_no)
    else:
        require(not req.picks, 422, "BAD_SELECTION", "批量和手动选择不能混合")
        for r in accepted if req.mode == "latest" else reversed(accepted):
            slot_key = r.get("slot_key", r["station_id"])
            if req.mode == "latest" and slot_key in seen:
                continue
            seen.add(slot_key)
            key = r["group_id"], r["location_id"], r["tx_site_id"]
            ordinal[key] += 1
            require(
                ordinal[key] == 1 or len(base["groups"][key[0]]["tx"]) == 1,
                409,
                "AMBIGUOUS_ROUND",
                "多 BS 复测须手动指定各次录制的轮次",
            )
            selected[r["package_id"]] = (r["review_id"], ordinal[key])
    return selected


def saved(cx, key):
    return {
        r[0]: (r[1], r[2])
        for r in cx.execute(
            "SELECT package_id,review_id,round_no FROM selection JOIN visible_package USING(package_id) WHERE dataset_id=? ORDER BY package_id",
            (key,),
        )
    }


def build(base, choices, selected):
    spec = base["spec"]
    recipe = spec["recipe"]
    seq = recipe["strategy"] == "sequence"
    flat = spec["layout"] == "independent"
    roles = spec["roles"]
    covered = set()
    occupied = set()
    for g in base["groups"].values():
        g.update(cells=[], rounds=[(loc, 1) for loc in g["targets"]], steps=1)
    for pid, (review, round_no) in sorted(selected.items()):
        c = choices.get(pid)
        require(
            c and c["status"] == "accepted" and c["review_id"] == review and review,
            409,
            "SOURCE_CHANGED",
            "审核结论或范围已变更，请重新选样",
            package_id=pid,
        )
        g = base["groups"][c["group_id"]]
        loc = c["location_id"]
        key = (c["group_id"], loc, round_no, c["tx_site_id"])
        require(
            key not in occupied,
            409,
            "AMBIGUOUS_ROUND",
            "同位置同轮次的同一 BS 只能选一组",
        )
        occupied.add(key)
        covered.add(c.get("slot_key", c["station_id"]))
        count = (recipe["last"] or c["target_count"]) - recipe["first"] + 1
        require(
            0 < count <= c["target_count"] - recipe["first"] + 1,
            422,
            "BAD_WINDOW",
            "选包区间超出正式窗口",
        )
        g["steps"] = max(g["steps"], count if seq else 1)
        g["cells"].append({**c, "round_no": round_no})
    missing = []
    estimate = 0
    for gid, g in base["groups"].items():
        more = {
            (r["location_id"], r["round_no"]) for r in g["cells"] if r["round_no"] > 1
        }
        g["rounds"] += sorted(more)
        g["tx_ids"] = list(g["tx"])
        txpos = {k: i for i, k in enumerate(g["tx_ids"])}
        pos = {v: i for i, v in enumerate(g["rounds"])}
        for r in g["cells"]:
            r["row"] = pos[r["location_id"], r["round_no"]]
            r["column"] = txpos[r["tx_site_id"]]
        g["cells"].sort(key=lambda c: (c["row"], c["column"]))
        if not flat:
            for loc, n in g["rounds"]:
                for tx in g["tx_ids"]:
                    if (gid, loc, n, tx) not in occupied:
                        missing.append([gid, loc, n, tx])
        tones = len(axis(g["config"])[0])
        uplink = g["config"].get("direction") == "UL"
        lanes = 1 if uplink else len(roles)
        shape = [len(g["cells"]) * lanes] if flat else [len(pos), len(txpos)]
        axes = ["link"] if flat else ["sample", "bs" if uplink else "tx"]
        if seq:
            axes.append("snapshot")
            shape.append(g["steps"])
        if not flat and lanes > 1:
            axes.append("role")
            shape.append(len(roles))
        g.update(shape=[*shape, tones], axes=[*axes, "subcarrier"])
        estimate += sum(
            (c["target_count"] + g["steps"]) * lanes * tones * 8 + 24000
            for c in g["cells"]
        )
    required = {sid for sid, r in base["stations"].items() if r["required"]}
    base.update(
        missing_stations=sorted(required - covered),
        missing_cells=missing,
        required=len(required),
        covered=len(required & covered),
        selected=len(selected),
        estimated_bytes=estimate,
    )
    return base
