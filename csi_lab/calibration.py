"""One measured phase reference for preview, planning and frozen exports."""

import io
import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Request
from pydantic import Field

from multi_view import load_template

from . import processing
from .http import Body, find, read, require
from .radio import legs, runtime_radio
from .store import rows

router = APIRouter()
FILE = Path(__file__).resolve().parents[1] / "he20_com13.csv"
K = np.r_[np.arange(-122, -1), np.arange(2, 123)]
SUPPORT = "S31 发射（ID 2） · CH 1 / 6 / 11 · HE SU 20 MHz · mode 4 · 自动 LTF · 242 个有效子载波"


def digest(factor):
    return sha256(np.asarray(factor, dtype="<c8").tobytes()).hexdigest()


@lru_cache(maxsize=2)
def parse(raw):
    return load_template(io.BytesIO(raw))


def load():
    try:
        return parse(FILE.read_bytes()), ""
    except OSError:
        return None, "缺少或无法读取 he20_com13.csv"
    except (ValueError, IndexError, TypeError):
        return None, "he20_com13.csv 频点、相位或复数系数无效"


def descriptor(factor):
    return {
        "name": "COM13 固定相位模板 · HE20",
        "source": "he20_com13.csv",
        "created_at": None,
        "package_id": None,
        "version": processing.VERSION,
        "support": SUPPORT,
        "slots": 245,
        "tones": len(K),
        "sha256": digest(factor) if factor is not None else None,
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
    if tx != 2:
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


def checked(cfg=None, tx=None, k=None, label=""):
    factor, error = load()
    if cfg is not None and not error:
        error = mismatch(cfg, tx, k)
    require(
        not error,
        422,
        "BAD_TEMPLATE",
        f"{label} 模板不可用 · {error}。支持 {SUPPORT}".strip(),
    )
    return factor


def task_config(cx, task, leg):
    cfg = runtime_radio(json.loads(task["radio"]), leg)
    return cfg, find(cx, "device", cfg["tx_device_id"])["firmware_id"]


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
    factor, error = load()
    entries = []

    def add(label, cfg, tx):
        reason = error or mismatch(cfg, tx)
        entries.append(
            {
                "label": label,
                "radio": f"CH {cfg['channel']} · {cfg['phy']} · {cfg['bandwidth_hz'] // 1000000} MHz",
                "reason": reason,
                "allowed": not reason,
            }
        )

    with read(request) as (cx, _):
        if body.task_ids:
            for key in dict.fromkeys(body.task_ids):
                task = find(cx, "task", key)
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
                    s["devices"].get("tx", {}).get("firmware_id"),
                )
    return dict(**descriptor(factor), error=error, entries=entries)
