"""Group published stations by an exact physical setup before ordering the route."""

import json
import math
from itertools import pairwise
from typing import Literal

import numpy as np
from pydantic import Field

from .geometry import XYZ
from .http import Body, Label, find, require
from .plans import detail_task, editable, station_rows
from .radio import legs, runtime_radio
from .store import digest, encode, rows


class Scope(Body):
    task_ids: list[Label] = Field(min_length=1)
    order: Literal["task", "rx", "tx", "shortest", "custom"] = "rx"
    review: Literal["each", "visit"] = "each"
    gaps_only: bool = True
    group_channel: bool = False
    # An explicit operator statement may fill absent orientation/installation
    # evidence. It never overrides conflicting facts or merges different IDs.
    setup_note: Label | None = None
    start_m: dict[Label, XYZ] | None = None
    custom: list[list[Label]] | None = None
    wiring_id: Label | None = None
    station_ids: list[Label] | None = None


def station_status(cx, job_id):
    return {
        s["station_id"]: s
        for s in rows(
            cx,
            """SELECT r.station_id,
        json_group_array(DISTINCT r.leg) FILTER(WHERE p.status='accepted') AS accepted,max(p.status='pending_review') AS pending,
        max(r.state IN ('settling','arming','recording','draining','finalizing')) AS busy,
        max(p.package_id) AS latest
        FROM visible_task t JOIN visible_station s USING(task_id) JOIN visible_run r USING(station_id)
        LEFT JOIN visible_package p USING(run_id) WHERE t.job_id=? GROUP BY r.station_id""",
            job_id,
        )
    }


def task_info(cx, key, job_id):
    t = detail_task(cx, key)
    require(
        t["job_id"] == job_id and t["active_plan_version_id"],
        409,
        "PLAN_CHANGED",
        "请选择同一 Job 已发布的 Task",
        task_id=key,
    )
    return {
        k: t[k]
        for k in (
            "task_id",
            "version",
            "name",
            "tx_device_id",
            "tx_site_id",
            "radio",
            "capture",
            "install",
            "active_plan_version_id",
        )
    }


def layout(tx, station, task, devices):
    by_role = {r["role"]: r for r in task["radio"]["rx"]}
    points = []
    for r in [{"role": "tx", **tx}, *station["rx"]]:
        role = r["role"]
        spec = by_role.get(role)
        dev = devices[spec["device_id"] if spec else task["tx_device_id"]]
        points.append(
            {
                "role": role,
                "point_id": r["location_id"] if spec else tx["tx_site_id"],
                "code": r["code"],
                "xyz_m": r["xyz_m"],
                "reference": r["reference"],
                "orientation": r.get("orientation") or r.get("default_orientation"),
                "movement": spec["movement"] if spec else "tx",
                "device_id": dev["device_id"],
                "physical_id": dev["physical_id"],
                "label": dev["alias"] or dev["label"],
            }
        )
    return {
        "points": points,
        "install": task["install"],
        "unknown": not task["install"]
        or any(not p["orientation"] or not p["physical_id"] for p in points),
    }


def coords(v):
    return {p["device_id"]: p["xyz_m"] for p in v["setup"]["points"]}


def distance(a, b):
    return sum(math.dist(a[k], b[k]) for k in a.keys() & b.keys())


def length(route, start):
    vectors = [coords(v) for v in route]
    if start:
        vectors.insert(0, start)
    return sum(distance(a, b) for a, b in pairwise(vectors))


def shortest(visits, start):
    # Coordinates are indexed by physical device, not a transient role or port.
    # Greedy candidates use stable list-order ties. Also compare the original
    # sequence and a serpentine pass so greedy can never worsen either.
    if len(visits) < 2:
        return visits
    base = start or coords(visits[0])
    locations = [coords(v) for v in visits]
    ids = sorted(set().union(*locations))

    def vec(d):
        return [d.get(k, [np.nan] * 3) for k in ids]

    matrix = np.array([vec(d) for d in locations], dtype=float)
    point = np.array(vec(base))
    todo = np.arange(len(visits))
    greedy = []
    while todo.size:
        delta = matrix[todo] - point
        scores = np.nansum(np.sqrt(np.einsum("ijk,ijk->ij", delta, delta)), axis=1)
        pos = int(np.argmin(scores))
        i = todo[pos]
        greedy.append(visits[i])
        point = matrix[i]
        todo = np.delete(todo, pos)

    def snake(v):
        points = v["setup"]["points"]
        x, y, z = next(
            (p["xyz_m"] for p in points if p["movement"] == "moving"),
            points[0]["xyz_m"],
        )
        return z, y, x

    levels = {row: i for i, row in enumerate(sorted({snake(v)[:2] for v in visits}))}

    def key(v):
        z, y, x = snake(v)
        return z, y, -x if levels[z, y] % 2 else x

    return min(
        (visits, sorted(visits, key=key), greedy), key=lambda route: length(route, base)
    )


def order_visits(visits, scope):
    if scope.order == "shortest":
        return shortest(visits, scope.start_m)
    if scope.order == "custom" and scope.custom is not None:
        lookup = {l["station_id"]: v for v in visits for l in v["lines"]}
        ordered = []
        for group in scope.custom:
            require(
                group and group[0] in lookup,
                409,
                "ORDER_CHANGED",
                "自定义顺序含空站或重复站",
            )
            v = lookup[group[0]]
            lines = {l["station_id"]: l for l in v["lines"]}
            require(
                len(group) == len(lines) and set(group) == lines.keys(),
                409,
                "ORDER_CHANGED",
                "仅允许在同一布置内重排配置",
            )
            for k in group:
                del lookup[k]
            ordered.append({**v, "lines": [lines[k] for k in group]})
        require(not lookup, 409, "ORDER_CHANGED", "自定义顺序缺少站次")
        return ordered
    if scope.order not in {"tx", "rx"}:
        return visits

    def key(v):
        tx, *rx = v["setup"]["points"]
        mobile = tuple(
            (p["code"], p["point_id"]) for p in rx if p["movement"] == "moving"
        )
        site = tx["code"], tx["point_id"]
        return (site, mobile) if scope.order == "tx" else (mobile, site)

    return sorted(visits, key=key)


def preview(cx, job_id, scope):
    job = find(cx, "job", job_id)
    scene = job["scene_version_id"]
    editable(cx, scene)
    require(
        len(set(scope.task_ids)) == len(scope.task_ids),
        422,
        "DUPLICATE",
        "请勿重复选择同一任务",
    )
    if scope.wiring_id:
        find(cx, "wiring", scope.wiring_id)
    devices = {d["device_id"]: d for d in rows(cx, "SELECT * FROM device")}
    tasks = {k: task_info(cx, k, job_id) for k in scope.task_ids}
    status = station_status(cx, job_id)
    selected = set(scope.station_ids) if scope.station_ids is not None else None
    grouped = {}
    excluded = {}
    for task_id, t in tasks.items():
        tx = find(cx, "tx_site", t["tx_site_id"])
        tx.update(
            xyz_m=[tx[k] for k in "xyz"],
            orientation=json.loads(tx["orientation"] or "null"),
        )
        for s in station_rows(cx, t["active_plan_version_id"]):
            sid = s["station_id"]
            if selected is not None:
                if sid not in selected:
                    continue
                selected.remove(sid)
            st = status.get(sid, {})
            needed = [
                leg
                for leg in legs(t["radio"])
                if not scope.gaps_only
                or leg not in json.loads(st.get("accepted", "[]"))
            ]
            skip = next(
                (
                    name
                    for name, yes in [
                        ("skipped", s["skip_reason"]),
                        ("active", st.get("busy")),
                        ("pending", st.get("pending")),
                        ("optional", scope.gaps_only and not s["required"]),
                        ("accepted", not needed),
                    ]
                    if yes
                ),
                None,
            )
            if skip:
                excluded[skip] = excluded.get(skip, 0) + 1
                continue
            setup = layout(tx, s, t, devices)
            separate = scope.order == "task" or (
                setup["unknown"] and not scope.setup_note
            )
            key = digest(encode([scene, setup, sid if separate else None]))
            visit = grouped.setdefault(key, {"setup": setup, "lines": []})
            visit["lines"].append(
                {
                    "task_id": task_id,
                    "legs": needed,
                    "plan_version_id": s["plan_version_id"],
                    "station_id": sid,
                    "station_no": s["ordinal"],
                    "original_version": s["version"],
                    "baseline_package": st.get("latest"),
                }
            )
    require(not selected, 409, "STATION_CHANGED", "部分站次已不在所选计划中")
    visits = list(grouped.values())
    if scope.group_channel:
        for v in visits:
            v["lines"].sort(key=lambda l: tasks[l["task_id"]]["radio"]["channel"])
    visits = order_visits(visits, scope)
    changes = []
    before = scope.start_m or {}
    for i, v in enumerate(visits, 1):
        v["ordinal"] = i
        v["move"] = [
            p["role"]
            for p in v["setup"]["points"]
            if before.get(p["device_id"]) != p["xyz_m"]
        ]
        before = coords(v)
        expanded = []
        for line in v["lines"]:
            t = tasks[line["task_id"]]
            for leg in line.pop("legs"):
                expanded.append({**line, "leg": leg})
                changes.append((runtime_radio(t["radio"], leg), t["capture"]))
        v["lines"] = expanded
    data = {
        "job_id": job_id,
        "plans": tasks,
        "scope": scope.model_dump(),
        "visits": visits,
        "excluded": excluded,
        "groups": len(changes),
        "switches": sum(a != b for a, b in pairwise(changes)),
        "distance_m": round(length(visits, scope.start_m), 4),
    }
    data["preview_hash"] = digest(encode(data))
    return data
