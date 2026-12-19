"""Validated, read-only post-processing for package previews and publication."""

import json
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from multi_view import TEMPLATE

from . import processing as dsp
from .archive import chunks, read_lane
from .http import Label, Problem, find, read, require
from .objects import load
from .packages import index_for, package_info

router = APIRouter()


class Preview(dsp.Recipe):
    roles: list[Label] = Field(default_factory=list, max_length=2)
    basis: Literal["paired", "item_valid"] = "paired"
    extent: Literal["official", "retained"] = "official"
    display: int = Field(default=1, ge=1)


def source(store, cx, key):
    group = package_info(cx, key)
    require(group["manifest_asset_id"], 409, "NOT_SEALED", "请等待录制结束")
    try:
        asset = find(cx, "asset", group["manifest_asset_id"])
        manifest = json.loads(load(store, asset))
        index = index_for(store, cx, key)
        require(
            manifest["package_id"] == key
            and manifest["index_sha256"]
            == find(cx, "asset", group["index_asset_id"])["sha256"],
            409,
            "CORRUPT",
            "归档索引与清单不符",
        )
        lanes = {}
        for item in group["items"]:
            r = item["role"]
            blocks = chunks(cx, item["item_id"])
            require(
                [b["sha256"] for b in blocks]
                == [b["sha256"] for b in manifest["chunks"][r]],
                409,
                "CORRUPT",
                "归档块与清单不符",
            )
            lanes[r] = read_lane(store, blocks)
        return group, manifest, index, lanes
    except (ValueError, OSError) as exc:
        raise Problem(409, "CORRUPT", "封存档案校验失败") from exc


def compute(bundle, req):
    _group, manifest, index, lanes = bundle
    cfg = json.loads(manifest["session"]["config"])
    roles = req.roles or list(lanes)
    require(
        set(roles) <= set(lanes)
        and len(set(roles)) == len(roles)
        and (req.basis == "paired" or len(roles) == 1),
        422,
        "BAD_ROLES",
        "单路窗口请指定唯一路，联合窗口请使用共同事件",
    )
    events = [
        ev
        for ev in index["events"]
        if (req.extent == "retained" or ev["window_no"])
        and (
            ev["status"] != "unmatched"
            if req.basis == "paired"
            else ev["source_index"][roles[0]] is not None
        )
    ]
    last = req.last if req.last is not None else len(events)
    require(
        req.first <= last <= len(events),
        422,
        "BAD_WINDOW",
        "窗口超出有效包范围",
        available=len(events),
    )
    events = events[req.first - 1 : last]
    k, hz = dsp.axis(cfg)
    factor = None
    if req.processing.template:
        tx = next(
            (
                json.loads(d["mapping"])
                for d in manifest["devices"]
                if d["role"] == "tx"
            ),
            {},
        )
        require(
            TEMPLATE is not None
            and tx.get("firmware_id") == 2
            and cfg["channel"] in (1, 6, 11)
            and cfg["mode_id"] == 4
            and cfg["ltf"] == "auto"
            and len(k) == 242,
            422,
            "BAD_TEMPLATE",
            "仅支持 S31 发射、CH1/6/11、HE SU 自动训练字段",
        )
        factor = TEMPLATE[k + 122]
    raw = {}
    adjusted = {}
    params = {}
    for r in roles:
        frames = [lanes[r][ev["source_index"][r]] for ev in events]
        raw[r] = dsp.decode(frames, cfg)
        adjusted[r], params[r] = dsp.process(raw[r], k, req.processing, factor)
    result, choice = dsp.represent(adjusted, req)
    return k, hz, events, raw, adjusted, params, result, choice, factor


def trace(z):
    return {"i": z.real.tolist(), "q": z.imag.tolist()}


@router.post("/packages/{key}/preview")
def preview(request: Request, key: str, data: Preview):
    with read(request) as (cx, _):
        bundle = source(request.app.state.store, cx, key)
    k, hz, events, raw, z, params, result, choice, _ = compute(bundle, data)
    i = data.display - 1 if data.strategy == "sequence" else 0
    require(i < len(events), 422, "BAD_PACKET", "超出预览范围")
    sample = None if data.strategy == "mean" else choice["indices"][i]
    return {
        "frequencies_hz": hz.tolist(),
        "subcarrier_indices": k.tolist(),
        "choice": choice,
        "event": events[sample] if sample is not None else None,
        "contributors": [events[j] for j in choice["indices"]],
        "recipe": data.model_dump(),
        "links": {
            r: {
                "raw": trace(raw[r][sample]) if sample is not None else None,
                "result": trace(result[r][i]),
                "params": params[r],
                "before": dsp.quality(raw[r], k),
                "after": dsp.quality(z[r], k),
            }
            for r in result
        },
    }
