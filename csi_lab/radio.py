"""Normalize planned configurations against the CSI4 firmware limits."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from .capacity import CACHE_TARGET, WIRED_TARGET
from .hardware.protocol import MODES, choices, expected
from .http import Body, Change, Label, command, find, match, read, require
from .store import now, one, rows, uid

router = APIRouter()
CHANNELS = (1, 6, 11, 157)


def seed(store):
    with store.transaction(True) as cx:
        for i, name in enumerate(("C5 A", "C5 B", "S31")):
            cx.execute(
                """INSERT INTO device(device_id,firmware_id,model,label,created_at)
                VALUES(?,?,?,?,?) ON CONFLICT(firmware_id) DO NOTHING""",
                (uid(), i, "S31" if i == 2 else "C5", name, now()),
            )


class RX(Body):
    role: Label
    device_id: Label
    path: Literal["auto", "usb", "cache"] = "auto"
    movement: Literal["fixed", "moving"] = "moving"
    purpose: Literal["target", "reference"] = "target"


class Devices(Body):
    tx_device_id: Label
    tx_path: Literal["auto", "usb", "ethernet", "air"] = "auto"
    rx: list[RX] = Field(min_length=1, max_length=2)


class Option(Body):
    channel: int
    mode_id: int
    ltf: Literal["auto", "force_lltf"] = "auto"
    period_us: int = 10000


class Capture(Body):
    strategy: Literal["valid_count"] = "valid_count"
    target_count: int = Field(default=100, ge=1, le=WIRED_TARGET)
    settle_ms: int = Field(default=3000, ge=0)


def physical(option):
    mode = option.mode_id
    ch = option.channel
    require(
        ch in CHANNELS
        and mode in choices(ch)
        and expected(mode, False)[1] > 0
        and 500 <= option.period_us <= 100000,
        422,
        "UNSUPPORTED_PHY",
        "不支持该信道、间隔或 CSI 格式",
    )
    force = option.ltf == "force_lltf" or mode == 0
    fmt, length = expected(mode, force)
    secondary = (1 if ch == 157 else 2) if mode in (2, 12) else 0
    primary = (5000 + 5 * ch if ch == 157 else 2407 + 5 * ch) * 1000000
    return {
        **option.model_dump(),
        "ltf": "force_lltf" if force else "auto",
        "phy": MODES[mode],
        "primary_hz": primary,
        "center_hz": primary + {0: 0, 1: 10000000, 2: -10000000}[secondary],
        "secondary": secondary,
        "bandwidth_hz": 40000000 if secondary else 20000000,
        "fmt": fmt,
        "length": length,
    }


def normalize(cx, devices, option, capture):
    result = physical(option)
    ids = {d["device_id"]: d["firmware_id"] for d in rows(cx, "SELECT * FROM device")}
    tx = ids.get(devices.tx_device_id)
    rx = [ids.get(r.device_id) for r in devices.rx]
    require(
        tx in (0, 1, 2)
        and set(rx) <= {0, 1}
        and tx not in rx
        and len(set(rx)) == len(rx)
        and all(r.role != "tx" for r in devices.rx)
        and len({r.role for r in devices.rx}) == len(rx),
        422,
        "DEVICE_CONFLICT",
        "收发角色、板卡或归属冲突",
    )
    require(
        tx != 2 or option.channel != 157, 422, "UNSUPPORTED_PHY", "S31 不支持 CH157"
    )
    require(
        devices.tx_path != "ethernet" or tx == 2, 422, "BAD_PATH", "RJ45 控制仅支持 S31"
    )
    cache = [r.role for r in devices.rx if r.path == "cache"]
    require(
        not cache or devices.tx_path != "air",
        422,
        "BAD_PATH",
        "缓存回传需要有线控制 Tx",
    )
    limit = CACHE_TARGET if cache else WIRED_TARGET
    require(
        capture.target_count <= limit,
        422,
        "CAPACITY_EXCEEDED",
        "目标超过板端上限",
        limit=limit,
        roles=cache,
    )
    return {**result, **devices.model_dump(), "planned_limit": limit}


@router.get("/devices")
def list_devices(request: Request):
    with read(request) as (cx, _):
        items = rows(cx, "SELECT * FROM device ORDER BY firmware_id")
        for d in items:
            d["label"] = d["alias"] or d["label"]
        return {"items": items}


class Rename(Body):
    alias: Label | None
    physical_id: Label


@router.patch("/devices/{key}")
def rename(request: Request, key: str, data: Rename):
    def apply(cx, who):
        d = find(cx, "device", key)
        match(request, d)
        require(
            d["physical_id"] == data.physical_id,
            409,
            "DEVICE_CHANGED",
            "请先核对板端物理标识",
        )
        if data.alias:
            require(
                len(data.alias) <= 32
                and not one(
                    cx,
                    "SELECT 1 FROM device WHERE device_id<>? AND (label=? OR alias=?)",
                    key,
                    data.alias,
                    data.alias,
                ),
                422,
                "BAD_ALIAS",
                "请使用不同的设备别名，最多 32 个字符",
            )
        cx.execute(
            "UPDATE device SET alias=?,version=version+1 WHERE device_id=?",
            (data.alias, key),
        )
        return Change("device.renamed", key, find(cx, "device", key))

    return command(request, data, apply)


@router.get("/capabilities")
def capabilities(request: Request):
    with read(request):
        modes = [
            physical(Option(channel=c, mode_id=m))
            for c in CHANNELS
            for m in choices(c)
            if expected(m, False)[1]
        ]
        return {
            "version": 1,
            "modes": modes,
            "min_period_us": 500,
            "max_period_us": 100000,
            "count_limit": WIRED_TARGET,
            "cache_limit": CACHE_TARGET,
            "requires_device_check": True,
        }


def legs(plan):
    """Ordered independent transmissions at one BS/UE placement."""
    direction = plan.get("direction", "DL")
    return (["DL"] if direction != "UL" else []) + (
        ["UL:" + r["role"] for r in plan["rx"]] if direction != "DL" else []
    )


def runtime_radio(plan, leg):
    """Translate spatial BS/UE slots into one real Tx and physical receiver(s)."""
    require(leg in legs(plan), 422, "BAD_LEG", "当前计划中没有这个收发组")
    if leg == "DL":
        return {**plan, "direction": "DL", "leg": "DL"}
    ue = next(r for r in plan["rx"] if r["role"] == leg[3:])
    return {
        **plan,
        "direction": "UL",
        "leg": leg,
        "tx_device_id": ue["device_id"],
        "tx_path": "auto",
        "rx": [
            {
                **ue,
                "device_id": plan["tx_device_id"],
                "movement": "fixed",
                "path": "auto",
            }
        ],
    }


def deployment(cx, devices, option, capture, direction):
    # The original names are persisted spatial keys, not runtime signal roles.
    ids = [devices.tx_device_id, *(r.device_id for r in devices.rx)]
    roles = [r.role for r in devices.rx]
    require(
        len(set(ids)) == len(ids)
        and len(set(roles)) == len(roles)
        and "tx" not in roles,
        422,
        "DEVICE_CONFLICT",
        "BS 与各 UE 必须使用不同板卡和唯一角色",
    )
    if direction != "DL":
        require(
            find(cx, "device", devices.tx_device_id)["firmware_id"] != 2,
            422,
            "DEVICE_CONFLICT",
            "上行 BS 需要接收 CSI，请选 C5。S31 仅能发射",
        )
    if direction == "BOTH":
        require(
            all(
                find(cx, "device", r.device_id)["firmware_id"] != 2 for r in devices.rx
            ),
            422,
            "DEVICE_CONFLICT",
            "双向测量需要 BS 和 UE 都能收发，请使用 C5",
        )
    plan = {**physical(option), **devices.model_dump(), "direction": direction}
    limits = []
    for leg in legs(plan):
        actual = runtime_radio(plan, leg)
        config = normalize(
            cx, Devices(**{k: actual[k] for k in Devices.model_fields}), option, capture
        )
        limits.append(config["planned_limit"])
    return {**plan, "planned_limit": min(limits)}
