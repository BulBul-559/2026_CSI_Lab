"""Read-only adapter from the live window and sealed archives to the CSI plotter."""

import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse

from . import calibration, control, live, packages
from .frames import Frame, unpack
from .http import find, read, require
from .objects import load
from .resources import PLOT_PAGE
from .signal.waveform import ROWS, LabFrame, differential, render
from .store import now

router = APIRouter()
page = PLOT_PAGE


@router.get("/sessions/{key}/plots")
@router.get("/packages/{key}/plots")
def chart(request: Request, key: str):
    with read(request):
        return FileResponse(
            page, media_type="text/html", headers={"X-Frame-Options": "SAMEORIGIN"}
        )


def archived(store, cx, key, end):
    pkg = packages.package_info(cx, key)
    s = control.detail(cx, find(cx, "run", pkg["run_id"])["session_id"])
    index = packages.index_for(store, cx, key)
    events = [
        e for e in index["events"] if e["window_no"] or pkg["status"] == "incomplete"
    ]
    events = events[:end]
    data = {}
    for lane in pkg["items"]:
        role = lane["role"]
        ids = [
            e["source_index"][role]
            for e in events
            if e["source_index"][role] is not None
        ]
        wanted = set(ids)
        frames = {}
        for block in packages.chunks(cx, lane["item_id"]):
            if any(
                i in wanted
                for i in range(
                    block["source_index"], block["source_index"] + block["record_count"]
                )
            ):
                frames.update(
                    {
                        f.source_index: f
                        for f in unpack(load(store, block))
                        if f.source_index in wanted
                    }
                )
        data[role] = (
            [frames[i] for i in ids],
            frames[ids[0]] if ids else None,
            0,
            False,
        )
    return s, data


def current(store, cx, key):
    s = control.detail(cx, key)
    require(
        s["state"] in ("configuring", "ready", "stopping"),
        409,
        "STALE_PREVIEW",
        "会话已结束",
    )
    data = {}
    for r in s["config"]["rx"]:
        role = r["role"]
        ctx = live.context(cx, s, role)
        batch = store.live.get(ctx, None, 4096)
        age = (now() - (batch["received_at"] or 0)) / 1000
        frames = [
            Frame.from_wire(i, row)
            for i, row in enumerate(batch["frames"])
            if not row[7]
        ]
        ref = batch.get("reference")
        data[role] = (
            frames,
            Frame.from_wire(0, ref) if ref else None,
            age,
            batch["display_gap"],
        )
    return s, data


def draw(s, data, q, replay):
    cfg = s["config"]
    tx = s["devices"]["tx"]["firmware_id"]
    size = cfg["length"]
    receivers = []
    links = []
    notes = []

    def convert(f):
        return LabFrame(
            f.seq, f.tx_us, 0, f.drops, f.rssi, f.invalid, f.qi[:size], f.noise_floor
        )

    for role, (frames, ref, age, gap) in data.items():
        d = s["devices"][role]
        name = "C5 " + role
        if gap:
            notes.append(name + " 预览有跳帧")
        if not replay and d["path"] == "cache":
            notes.append(name + " 使用板端缓存，封存后可回看")
        elif not replay and age > 1:
            notes.append(name + (" 已停更，显示最后窗口" if frames else " 等待 CSI"))
        links.append(
            {
                "name": name,
                "port": d["port"],
                "fmt": f"{cfg['phy']} · {size} B · CH {cfg['channel']}",
            }
        )
        receivers.append(
            SimpleNamespace(
                name=d["port"],
                rows=[convert(f) for f in frames],
                reference=convert(ref or frames[0]) if frames else None,
                count=len(frames),
                bad=None,
                last=time.monotonic() - age,
            )
        )
    eligible = tx == 2 and cfg["channel"] in (1, 6, 11)
    link = calibration.transmitter(s["devices"])
    key = calibration.family(link)
    reference, error = calibration.load(key) if key else (None, "收发设备不匹配")
    reason = error or calibration.mismatch(cfg, link)
    factor = reference if not reason and q.get("template") == ["1"] else None
    # Only the new archive controls request a variable grid. Keep the legacy
    # packet response at 200 rows for already-open pages and live monitors.
    packet_limit = None
    if replay and q.get("axis") == ["packet"] and "window" in q:
        window = q["window"][0]
        if window == "all":
            packet_limit = max((r.count for r in receivers), default=0)
        else:
            require(
                len(window) <= 5
                and window.isascii()
                and window.isdigit()
                and int(window) > 0,
                422,
                "BAD_WINDOW",
                "逐包窗口应为 all 或正整数",
            )
            packet_limit = int(window)
    meta, pixels = render(
        receivers, q, size // 2, factor, packet_limit=packet_limit, clock=time.monotonic
    )
    if not meta:
        meta.update(paired=0, union=0)
    if eligible and len(receivers) == 2 and q.get("spatial") == ["1"]:
        # With independent lanes, only the shared suffix of the displayed
        # windows can contribute to the phase difference.
        pairs = meta.get("packetPairs", ROWS)
        meta["spatial"] = differential(receivers, limit=pairs) if pairs else None
    meta.update(
        templateName=calibration.NAMES.get(key),
        templateLoaded=reference is not None,
        templateAllowed=not reason,
        templateReason=reason,
        templateOn=factor is not None,
        tx=s["devices"]["tx"]["port"],
        period=cfg["period_us"],
        settings=[
            tx,
            cfg["channel"],
            cfg["mode_id"],
            int(cfg["ltf"] == "force_lltf"),
            cfg["period_us"],
        ],
        paused=False,
        state="归档回放" if replay else "预览",
        width=size // 2,
        error=" · ".join(notes),
        links=links,
    )
    return Response(
        json.dumps(meta, ensure_ascii=False, allow_nan=False).encode() + b"\n" + pixels,
        media_type="application/octet-stream",
    )


@router.get("/sessions/{key}/wave")
@router.get("/packages/{key}/wave")
def wave(request: Request, key: str, end: int | None = Query(default=None, ge=1)):
    store = request.app.state.store
    replay = "/packages/" in request.url.path
    with read(request) as (cx, _):
        s, data = archived(store, cx, key, end) if replay else current(store, cx, key)
    return draw(s, data, parse_qs(request.url.query), replay)
