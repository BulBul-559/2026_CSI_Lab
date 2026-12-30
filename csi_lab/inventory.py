"""Shared node lease, connection inventory and per-session path resolution."""

import json
from copy import deepcopy

from .capacity import CACHE_TARGET, RANGE_PROTOCOL, WIRED_TARGET, range_issue
from .http import find, require
from .store import emit, now, one, rows

LEASE = 6000
FRESH = 60000
BEAT_TTL = 6000
PATH = {"usb": "USB", "ethernet": "RJ45", "cache": "无线缓存", "air": "无线控制"}


def stable_links(boards):
    """An increasing uptime is not a new connection."""
    result = deepcopy(boards)
    for board in result:
        if board.get("info"):
            board["info"].pop("uptime_ms", None)
    return result


def register_identities(cx, boards):
    """Pin only unambiguous INFO, never a COM address or a fallback route."""
    for d in rows(cx, "SELECT * FROM device WHERE physical_id IS NULL"):
        identities = {
            b["info"]["physical_id"]
            for b in boards
            if b["firmware_id"] == d["firmware_id"] and b.get("info")
        }
        if len(identities) != 1:
            continue
        physical = identities.pop()
        if any(
            b.get("info")
            and b["info"]["physical_id"] == physical
            and b["firmware_id"] != d["firmware_id"]
            for b in boards
        ):
            continue
        if cx.execute(
            "UPDATE OR IGNORE device SET physical_id=?,version=version+1 WHERE device_id=? AND physical_id IS NULL",
            (physical, d["device_id"]),
        ).rowcount:
            emit(cx, "device.identified", d["device_id"], d["version"] + 1)


def conflict_reason(dev, links):
    # INFO can arrive twice for one S31 (USB + Ethernet) or via separate
    # radio bridges. A route without INFO cannot prove or contradict identity.
    reports = [b["info"] for b in links if b.get("info")]
    identities = {i["physical_id"] for i in reports}
    if dev["physical_id"]:
        identities.add(dev["physical_id"])
    if len(identities) > 1 or any(b.get("identity_conflict") for b in links):
        return "物理标识与台账或其他接入路径不一致，请核对板卡"
    # Uptime changes between probes. Boot, firmware and idle state must agree.
    for key, label in (
        ("boot_id", "启动标识"),
        ("firmware", "固件版本"),
        ("build_id", "固件构建"),
        ("protocols", "回传协议"),
        ("idle", "空闲状态"),
    ):
        if any(info[key] != reports[0][key] for info in reports[1:]):
            return f"同一板卡各路径上报的{label}不一致，请等待设备稳定后重新检测"
    if len({b["node_id"] for b in links if not fallback(b)}) > 1:
        return "归属冲突，请只保留实际接入的节点"
    return None


def fallback(board):
    return (board["path"] == "cache" and board.get("cache_fallback")) or (
        board["path"] == "air" and board.get("air_fallback")
    )


def directory(cx, epoch):
    pinned = {
        d["physical_id"]: d["firmware_id"]
        for d in rows(cx, "SELECT * FROM device WHERE physical_id IS NOT NULL")
    }
    items = rows(
        cx,
        """SELECT node_id,name,node_instance_id,version,capabilities,
                       last_seen_at,revoked_at FROM node ORDER BY created_at""",
    )
    cutoff = now() - LEASE
    wired_lost = {}
    for n in items:
        caps = json.loads(n.pop("capabilities") or "{}")
        if not n["revoked_at"] and caps.get("hub_epoch") == epoch:
            for key, at in caps.get("wired_lost_at", {}).items():
                wired_lost[key] = max(at, wired_lost.get(key, 0))
        n["online"] = bool(
            not n["revoked_at"]
            and caps.get("hub_epoch") == epoch
            and n["last_seen_at"]
            and n["last_seen_at"] > cutoff
        )
        n["devices"] = caps.get("devices", [])
        n["route_revision"] = caps.get("route_revision", 0)
        n["peer_ip"] = caps.get("peer_ip")
        n["registration_id"] = caps.get("registration_id")
        for b in n["devices"]:
            if (
                b.get("info")
                and pinned.get(b["info"]["physical_id"], b["firmware_id"])
                != b["firmware_id"]
            ):
                b["identity_conflict"] = True
        n["driver"] = caps.get("driver")
        n["readout_protocol"] = caps.get("readout_protocol")
        n["protocol_issue"] = (
            f"{n['name']} 的 Agent 未确认 RANGE v{RANGE_PROTOCOL}，请升级该节点的 Agent 并重启"
            if n["online"] and n["readout_protocol"] != RANGE_PROTOCOL
            else None
        )
        n["trial_protocol"] = caps.get("trial_protocol")
        n["queue_protocol"] = caps.get("queue_protocol")
        n["telemetry"] = caps.get("telemetry", {})
        n["scanned_at"] = caps.get("scanned_at")
        n["ethernet"] = caps.get("ethernet")
        n["checks"] = caps.get("checks", {})
        n["presence"] = caps.get("presence", {})
        n["can_probe"] = not n["protocol_issue"] and caps.get("can_probe", False)
        n["completed_refresh"] = caps.get("completed_refresh")
    # A wireless candidate is not another owner when a different online
    # node has this board connected or explicitly assigned.
    claimed = {
        b["firmware_id"]
        for n in items
        if n["online"]
        for b in n["devices"]
        if not fallback(b)
    }
    for n in items:
        n["devices"] = [
            b for b in n["devices"] if not (fallback(b) and b["firmware_id"] in claimed)
        ]
        # A second PC may have heard the same board before its cable disappeared.
        for key, report in n["presence"].items():
            lost = wired_lost.get(key)
            if lost and report.get("proof_at", 0) < lost:
                report.update(seen_at=None, awaiting_wireless=True)
        for b in n["devices"]:
            if b["path"] in ("air", "cache"):
                lost = wired_lost.get(str(b["firmware_id"]))
                check = n["checks"].get(check_key(b))
                if lost and check and check["at"] <= lost:
                    del n["checks"][check_key(b)]
    return items


def check_key(board):
    return (
        f"{board['firmware_id']}:{board['path']}:{board['port']}:{board['hardware_id']}"
    )


def remember(cx, node, command, answer):
    """Only an actual firmware response verifies a cache board, never its registration."""
    caps = json.loads(node["capabilities"])
    checks = caps.setdefault("checks", {})
    reports = answer.evidence.get("boards", {}) if answer.ok else {}
    for role in command["assigned_roles"]:
        board = command["devices"][role]
        report = reports.get(role, {})
        if board["path"] == "air" and (answer.ok and report.get("source") != "air_csi"):
            # Prepare does not transmit and older agents only checked the bridge.
            continue
        # A failed grouped command cannot identify which endpoint failed.
        checks[check_key(board)] = {
            "at": now(),
            "ok": answer.ok,
            "error": "" if answer.ok else answer.error[:210],
            "capacity": report.get("cache_capacity"),
            "temperature": (report.get("actual") or {}).get("temperature_c")
            if isinstance(report.get("actual"), dict)
            else None,
        }
    cx.execute(
        "UPDATE node SET capabilities=? WHERE node_id=?",
        (json.dumps(caps), node["node_id"]),
    )


def radio_state(report, stamp):
    if stamp - report["at"] > BEAT_TTL:
        return "offline"
    if report["result"] in ("unsupported", "busy"):
        return "unverified"
    if (
        report["result"] in ("no_bridge", "bridge_error")
        or report["misses"] >= 2
        or (report["manual"] and report["misses"])
    ):
        return "offline"
    if report["seen_at"] is None:
        return "unverified"
    return "verified" if stamp - report["seen_at"] <= BEAT_TTL else "offline"


def status(cx, epoch):
    nodes = directory(cx, epoch)
    stamp = now()
    occupied = {
        r["node_id"]
        for r in rows(
            cx,
            """SELECT DISTINCT node_id FROM session_device
        JOIN session USING(session_id) WHERE state IN ('configuring','ready','stopping')""",
        )
    }
    devices = rows(cx, "SELECT * FROM device ORDER BY firmware_id")
    for dev in devices:
        dev["last_success"] = one(
            cx,
            """SELECT max(r.updated_at) AS at FROM run r JOIN session_device d USING(session_id)
            WHERE d.device_id=? AND r.state='completed'""",
            dev["device_id"],
        )["at"]
        dev["last_fault"] = one(
            cx,
            """SELECT s.ended_at AS at,s.fault FROM session s JOIN session_device d USING(session_id)
            WHERE d.device_id=? AND s.fault IS NOT NULL ORDER BY s.ended_at DESC LIMIT 1""",
            dev["device_id"],
        )
        links = dev["links"] = []
        for n in nodes:
            if n["revoked_at"]:
                continue
            for b in n["devices"]:
                if b["firmware_id"] != dev["firmware_id"]:
                    continue
                check = n["checks"].get(check_key(b))
                fresh = check and stamp - check["at"] <= FRESH and check["ok"]
                state = "unverified"
                radio = b["path"] in ("cache", "air")
                report = n["presence"].get(str(b["firmware_id"])) if radio else None
                paused = n["node_id"] in occupied
                if not n["online"]:
                    state = "offline"
                elif (
                    report and not paused and (not fresh or report["at"] >= check["at"])
                ):
                    state = radio_state(report, stamp)
                elif fresh:
                    state = "verified"
                elif (
                    b["path"] in ("usb", "ethernet")
                    and n["scanned_at"]
                    and stamp - n["scanned_at"] <= FRESH
                ):
                    state = "detected"
                links.append(
                    {
                        **b,
                        "node_id": n["node_id"],
                        "node_name": n["name"],
                        "available": n["online"],
                        "protocol_issue": n["protocol_issue"]
                        or range_issue(b.get("info")),
                        "state": state,
                        "presence": report,
                        "paused": paused,
                        "check": check,
                    }
                )
        active = [l for l in links if l["available"]]
        if not active:
            dev["state"] = "offline"
        elif reason := conflict_reason(dev, active):
            dev["state"] = "conflict"
            dev["conflict_reason"] = reason
        else:
            dev["state"] = next(
                s
                for s in ("verified", "detected", "unverified", "offline")
                if any(l["state"] == s for l in active)
            )
    bindings = rows(
        cx,
        """SELECT s.session_id,s.state,s.task_id,s.generation,r.state AS run_state,d.role,d.mapping
        FROM session s JOIN session_device d USING(session_id)
        LEFT JOIN run r ON r.session_id=s.session_id AND r.state IN ('settling','arming','recording','draining','finalizing')
        WHERE s.state IN ('configuring','ready','stopping')""",
    )
    return {
        "binding": (
            {
                **{
                    k: v for k, v in bindings[0].items() if k not in ("role", "mapping")
                },
                "devices": {r["role"]: json.loads(r["mapping"]) for r in bindings},
            }
            if bindings
            else None
        ),
        "nodes": nodes,
        "trial": one(
            cx,
            "SELECT device_check_id,state,invalid_reason FROM device_check WHERE state IN ('preparing','sending','draining','stopping','recovering') ORDER BY created_at DESC LIMIT 1",
        ),
        "devices": devices,
        "at": stamp,
        "lease_ms": LEASE,
        "fresh_ms": FRESH,
    }


def apply_paths(planned, paths, target):
    """Only change transport. Never replace the device, role, RF or placement."""
    radio = deepcopy(planned)
    require(
        set(paths) <= {"tx", *(r["role"] for r in radio["rx"])},
        422,
        "BAD_PATH",
        "连接方式中包含未知角色",
    )
    tx = radio["tx_path"] = paths.get("tx", radio["tx_path"])
    require(tx in ("usb", "ethernet", "air"), 422, "BAD_PATH", "发射端不支持此接入方式")
    for r in radio["rx"]:
        r["path"] = paths.get(r["role"], r["path"])
        require(
            r["path"] in ("usb", "cache"), 422, "BAD_PATH", "接收端不支持此接入方式"
        )
    cache = any(r["path"] == "cache" for r in radio["rx"])
    require(not cache or tx != "air", 422, "BAD_PATH", "无线缓存需要有线连接发射板")
    if cache:
        require(
            target <= CACHE_TARGET,
            422,
            "CAPACITY_EXCEEDED",
            f"目标 {target} 包超出无线缓存上限 {CACHE_TARGET} 包。请接回 USB 或降低目标后重建任务。",
        )
    radio["planned_limit"] = CACHE_TARGET if cache else WIRED_TARGET
    return radio


def compatible(planned, actual):
    if planned == actual:
        return True
    cfg = deepcopy(planned)
    if (
        "leg" not in cfg
        and cfg.get("direction", "DL") == "DL"
        and actual.get("leg") == "DL"
    ):
        # Deployment plans (including schema 16) omit the runtime leg.
        cfg.update(direction="DL", leg="DL")
    cfg["tx_path"] = actual.get("tx_path")
    cfg["planned_limit"] = actual.get("planned_limit")
    for a, b in zip(cfg["rx"], actual.get("rx", [])):
        a["path"] = b.get("path")
    return cfg == actual


def owners(cx, epoch):
    available = {}
    stamp = now()
    for node in directory(cx, epoch):
        if node["online"]:
            for board in node["devices"]:
                report = node["presence"].get(str(board["firmware_id"]))
                if (
                    board["path"] in ("air", "cache")
                    and report
                    and (
                        report.get("awaiting_wireless")
                        or radio_state(report, stamp) == "offline"
                    )
                ):
                    continue
                available.setdefault(board["firmware_id"], []).append((node, board))
    return available


def bind_paths(cx, inventory, planned, requested, target):
    """Choose current transports without changing the saved plan or its role order.

    A device can be offered by multiple wireless relays. Bind a buffered receiver
    to the wired sender's node, or an air sender to one of its actual USB receivers.
    Explicit paths are reserved for manual diagnostics and legacy clients.
    """
    ids = {d["device_id"]: d["firmware_id"] for d in rows(cx, "SELECT * FROM device")}

    def choose(identity, paths, default):
        return next(
            (
                d["path"]
                for _, d in inventory.get(ids.get(identity), [])
                if d["path"] in paths
            ),
            default,
        )

    selected = {
        "tx": choose(planned["tx_device_id"], ("usb", "ethernet", "air"), "usb"),
        **{
            r["role"]: choose(r["device_id"], ("usb", "cache"), "usb")
            for r in planned["rx"]
        },
    }
    radio = apply_paths(planned, {**selected, **requested}, target)
    tx = {"role": "tx", "device_id": radio["tx_device_id"], "path": radio["tx_path"]}
    mapping = {}
    if tx["path"] != "air":
        mapping["tx"] = resolve(cx, inventory, tx)
    for r in radio["rx"]:
        role = r["role"]
        require(role != "tx" and role not in mapping, 422, "BAD_ROLES", "接收角色冲突")
        nodes = [mapping["tx"]["node_id"]] if r["path"] == "cache" else []
        b = mapping[role] = resolve(cx, inventory, r, nodes)
        if nodes:
            require(
                b["node_id"] in nodes,
                409,
                "CACHE_UNAVAILABLE",
                f"{role} 路无线缓存需要同一节点的有线发射板",
                role=role,
            )
            require(
                (b.get("cache_capacity") or 0) >= target,
                409,
                "CACHE_UNAVAILABLE",
                f"{role} 路缓存容量不足，计划需要 {target} 包",
                role=role,
            )
    if tx["path"] == "air":
        nodes = [b["node_id"] for b in mapping.values()]
        b = mapping["tx"] = resolve(cx, inventory, tx, nodes)
        # Older manually configured agents use only the first receiver.
        require(
            b["node_id"] in (nodes if fallback(b) else nodes[:1]),
            409,
            "BAD_PATH",
            "无线控制发射板需要同节点的 USB 接收板桥接",
        )
    require(
        len({d["hardware_id"] for d in mapping.values()}) == len(mapping),
        409,
        "DEVICE_CONFLICT",
        "物理设备重复",
    )
    require(
        len({b["info"]["firmware"] for b in mapping.values()}) == 1,
        409,
        "BAD_PROTOCOL",
        "本组 CSI 固件版本不一致，请统一升级参与板卡后重新检测",
    )
    return radio, mapping


def resolve(cx, inventory, spec, preferred_nodes=()):
    dev = find(cx, "device", spec["device_id"])
    label, path = dev["label"], spec["path"]
    if path == "ethernet":
        require(dev["model"] == "S31", 422, "BAD_PATH", "仅 S31 支持 RJ45")
    options = inventory.get(dev["firmware_id"], [])
    require(
        options,
        409,
        "DEVICE_OFFLINE",
        f"{label} 未在在线节点上发现。请检查接线、节点进程和设备管理页。",
        device=label,
        path=path,
    )
    names = sorted({n["name"] for n, _ in options})
    reason = conflict_reason(dev, [{**b, "node_id": n["node_id"]} for n, b in options])
    require(
        not reason,
        409,
        "DEVICE_CONFLICT",
        f"{label}（{'、'.join(names)}）{reason}",
        device=label,
        path=path,
    )
    hits = [(n, b) for n, b in options if b["path"] == path]
    if hits and all(fallback(b) for _, b in hits):
        for node_id in preferred_nodes:
            selected = [(n, b) for n, b in hits if n["node_id"] == node_id]
            if selected:
                hits = selected
                break
    actual = "、".join(PATH[b["path"]] for n, b in options)
    require(
        len(hits) == 1,
        409,
        "PATH_MISMATCH",
        f"{label} 当前在 {names[0]} 可用{actual}，需要{PATH[path]}。请检查接线，无线发射需要 USB 接收板桥接。",
        device=label,
        path=path,
    )
    n, b = hits[0]
    require(not n["protocol_issue"], 409, "BAD_PROTOCOL", n["protocol_issue"] or "")
    info = b.get("info")
    issue = range_issue(info)
    require(
        not issue,
        409,
        "BAD_PROTOCOL" if info else "IDENTITY_UNKNOWN",
        f"{label} {issue}",
    )
    require(path in info["paths"], 409, "BAD_PROTOCOL", f"{label} 不支持当前路径")
    require(
        not dev["hardware_id"] or dev["hardware_id"] == b["hardware_id"],
        409,
        "DEVICE_CHANGED",
        f"{label} 物理身份已改变",
        role=spec["role"],
    )
    return {
        **b,
        "route_revision": n["route_revision"],
        "registration_id": n["registration_id"],
        "trial_protocol": n["trial_protocol"],
        "queue_protocol": n["queue_protocol"],
        "device_id": dev["device_id"],
        "node_id": n["node_id"],
        "node_instance_id": n["node_instance_id"],
    }
