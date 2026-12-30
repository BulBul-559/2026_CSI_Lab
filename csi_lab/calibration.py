"""Fixed phase references matched to physical links, independent of BS/UE roles."""

import io
import json
from functools import lru_cache
from hashlib import sha256

import numpy as np
from fastapi import APIRouter, Request
from pydantic import Field

from . import processing
from .http import Body, find, read, require
from .radio import legs, runtime_radio
from .resources import C5_TEMPLATE, S31_TEMPLATE
from .signal.spectrum import HE20_TONES, load_template
from .store import rows

router = APIRouter()
FILE = S31_TEMPLATE
PAIR_FILE = C5_TEMPLATE
K = HE20_TONES
SUPPORT = "CH 1 / 6 / 11 · HE SU 20 MHz · mode 4 · 自动 LTF · 242 个有效子载波"
NAMES = {"s31": "COM13 固定相位模板 · HE20", "c5": "C5 双向固定相位模板 · HE20"}


def family(tx):
    if type(tx) is int and tx in (0, 1):
        return "c5"
    if type(tx) is int and tx == 2:
        return "s31"
    return None


def transmitter(devices):
    """Only the measured C5 pair (0 → 1 or 1 → 0) can use the C5 reference."""
    tx = devices.get("tx", {}).get("firmware_id")
    receivers = [d.get("firmware_id") for role, d in devices.items() if role != "tx"]
    if family(tx) == "c5" and (receivers != [1 - tx] or type(receivers[0]) is not int):
        return None
    return tx


def archived_tx(manifest):
    return transmitter(
        {d["role"]: json.loads(d["mapping"]) for d in manifest["devices"]}
    )


def digest(factor):
    return sha256(np.asarray(factor, dtype="<c8").tobytes()).hexdigest()


@lru_cache(maxsize=4)
def parse(raw):
    return load_template(io.BytesIO(raw))


def load(key="s31"):
    if key not in NAMES:
        return None, "未找到与收发板匹配的相位模板"
    file = PAIR_FILE if key == "c5" else FILE
    try:
        return parse(file.read_bytes()), ""
    except OSError:
        return None, f"缺少或无法读取 {file.name}"
    except (ValueError, IndexError, TypeError):
        return None, f"{file.name} 频点、相位或复数系数无效"


def descriptor(factor, key="s31"):
    pair = key == "c5"
    return {
        "name": NAMES[key],
        "family": key,
        "source": C5_TEMPLATE.name if pair else S31_TEMPLATE.name,
        "created_at": "2026-12-22" if pair else None,
        "package_id": None,
        "version": processing.VERSION,
        "support": ("C5 A ↔ C5 B（ID 0 ↔ 1）" if pair else "S31 发射（ID 2）")
        + " · "
        + SUPPORT,
        "slots": 245,
        "tones": len(K),
        "sha256": digest(factor) if factor is not None else None,
    }


def combined_digest(cards):
    # Stable order. A single reference keeps its original full-grid digest.
    return sha256(
        "".join(f"{k}:{cards[k]['sha256']}\n" for k in sorted(cards)).encode()
    ).hexdigest()


def describe_set(keys):
    cards = {}
    for key in sorted(keys):
        factor, error = load(key)
        require(not error, 422, "BAD_TEMPLATE", error)
        cards[key] = descriptor(factor, key)
    if len(cards) == 1:
        return next(iter(cards.values()))
    return {
        "name": "C5 与 COM13 固定相位模板 · 按实际链路匹配",
        "version": processing.VERSION,
        "references": cards,
        "sha256": combined_digest(cards),
    }


def mismatch(cfg, tx, k=None):
    expected = {
        "mode_id": 4,
        "phy": "HE SU",
        "ltf": "auto",
        "bandwidth_hz": 20000000,
        "fmt": 4,
        "length": 490,
    }
    reasons = []
    if not family(tx):
        reasons.append("发射机 ID " + (str(tx) if tx is not None else "未记录"))
    if cfg.get("channel") not in (1, 6, 11):
        reasons.append(f"CH {cfg.get('channel', '未知')}")
    for key, val in expected.items():
        if cfg.get(key) != val:
            reasons.append(f"{key}={cfg.get(key, '未知')}")
    if not reasons:
        center = (2407 + 5 * cfg["channel"]) * 1000000
        if (
            cfg.get("center_hz") != center
            or cfg.get("primary_hz") != center
            or not np.array_equal(K, processing.axis(cfg)[0] if k is None else k)
        ):
            reasons.append("频点映射不匹配")
    return "、".join(reasons)


def checked(cfg=None, tx=2, k=None, label=""):
    error = mismatch(cfg, tx, k) if cfg is not None else ""
    if not error:
        factor, error = load(family(tx))
    require(
        not error,
        422,
        "BAD_TEMPLATE",
        f"{label} 模板不可用 · {error}。支持 {SUPPORT}".strip(),
    )
    return factor


def task_config(cx, task, leg):
    cfg = runtime_radio(json.loads(task["radio"]), leg)
    devices = {"tx": find(cx, "device", cfg["tx_device_id"])}
    for channel in cfg["rx"]:
        devices[channel["role"]] = find(cx, "device", channel["device_id"])
    return cfg, transmitter(devices)


class Inspect(Body):
    task_ids: list[str] = Field(default_factory=list, max_length=1000)
    roles: list[str] = Field(default_factory=list, max_length=2)
    session_id: str | None = None
    package_id: str | None = None


@router.post("/calibration/inspect")
def inspect(request: Request, body: Inspect):
    from .control import detail

    require(
        sum(map(bool, (body.task_ids, body.session_id, body.package_id))) <= 1,
        422,
        "BAD_SCOPE",
        "请指定一种核验范围",
    )
    entries = []
    cards = {}

    def add(label, cfg, tx):
        key = family(tx)
        if key and key not in cards:
            factor, error = load(key)
            cards[key] = dict(**descriptor(factor, key), error=error)
        card = cards.get(key, {})
        reason = card.get("error") or mismatch(cfg, tx)
        entries.append(
            {
                "label": label,
                "radio": f"CH {cfg['channel']} · {cfg['phy']} · {cfg['bandwidth_hz'] // 1000000} MHz",
                "reason": reason,
                "allowed": not reason,
                "name": card.get("name"),
                "source": card.get("source"),
                "sha256": card.get("sha256"),
            }
        )

    with read(request) as (cx, _):
        if body.task_ids:
            for key in dict.fromkeys(body.task_ids):
                task = find(cx, "task", key)
                require(
                    task.get("kind") != "iq",
                    422,
                    "WRONG_KIND",
                    "IQ 采集不使用 CSI 相位模板",
                )
                name = task["name"] or find(cx, "tx_site", task["tx_site_id"])["code"]
                for leg in legs(json.loads(task["radio"])):
                    if (
                        body.roles
                        and leg.startswith("UL:")
                        and leg[3:] not in body.roles
                    ):
                        continue
                    add(f"{name} · {leg}", *task_config(cx, task, leg))
        else:
            sid = body.session_id
            if body.package_id:
                sid = find(cx, "run", find(cx, "package", body.package_id)["run_id"])[
                    "session_id"
                ]
            ids = (
                [sid]
                if sid
                else [
                    r["session_id"]
                    for r in rows(
                        cx,
                        "SELECT session_id FROM session WHERE state IN ('ready','configuring','stopping')",
                    )
                ]
            )
            for key in ids:
                s = detail(cx, key)
                add(
                    "归档" if body.package_id else "当前会话",
                    s["config"],
                    transmitter(s["devices"]),
                )
    if not entries:
        for key in NAMES:
            factor, error = load(key)
            cards[key] = dict(**descriptor(factor, key), error=error)
    result = (
        next(iter(cards.values()))
        if len(cards) == 1
        else {
            "name": "固定相位模板 · HE20",
            "error": "、".join(c["error"] for c in cards.values() if c["error"]),
        }
    )
    return dict(**result, templates=list(cards.values()), entries=entries)
