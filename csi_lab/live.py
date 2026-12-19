"""A disposable, bounded preview window shared by both HTTPS listeners."""

import itertools
import struct
from collections import deque
from threading import Lock

from pydantic import Field

from .frames import Frame, pack
from .http import Body, Label, Problem, require
from .store import now, one


class Batch(Body):
    node_id: Label
    node_instance_id: Label
    hub_epoch: Label
    session_id: Label
    generation: int
    frame_epoch: int
    run_id: Label | None
    role: Label
    first: int = Field(ge=1)
    frames: list[list] = Field(min_length=1, max_length=96)


def context(cx, s, role):
    device = s["devices"].get(role)
    require(device and role != "tx", 403, "WRONG_SCOPE", "接收角色无效")
    run = one(
        cx,
        "SELECT run_id,frame_epoch,state FROM run WHERE session_id=? AND frame_epoch IS NOT NULL ORDER BY rowid DESC LIMIT 1",
        s["session_id"],
    )
    return {
        "session_id": s["session_id"],
        "generation": s["generation"],
        "frame_epoch": run["frame_epoch"] if run else s["frame_epoch"],
        "run_id": run and run["run_id"],
        "role": role,
        "source": device["path"],
        "state": run["state"] if run else s["state"],
    }


def validate(cx, s, b):
    ctx = context(cx, s, b.role)
    d = s["devices"][b.role]
    require(
        d["node_id"] == b.node_id
        and d["node_instance_id"] == b.node_instance_id
        and d["path"] == "usb",
        403,
        "WRONG_SCOPE",
        "无权发布此路预览",
    )
    require(
        s["state"] in ("configuring", "ready")
        and ctx["state"] in ("configuring", "ready", "recording", "draining")
        and (ctx["generation"], ctx["frame_epoch"], ctx["run_id"])
        == (b.generation, b.frame_epoch, b.run_id),
        409,
        "STALE_PREVIEW",
        "预览代次已改变",
    )
    cfg = s["config"]
    try:
        frames = [Frame.from_wire(i, row) for i, row in enumerate(b.frames)]
        pack(frames)
    except (ValueError, TypeError, struct.error, OverflowError) as exc:
        raise Problem(422, "BAD_FRAME", "预览帧无效") from exc
    require(
        all(
            (f.ch, f.secondary, f.fmt) == (cfg["channel"], cfg["secondary"], cfg["fmt"])
            and len(f.qi) in (cfg["length"], cfg["length"] + 2)
            for f in frames
        ),
        422,
        "BAD_FRAME",
        "预览信道或格式不符",
    )
    return [f.wire() for f in frames]


class Window:
    def __init__(self):
        self.lock = Lock()
        self.version = (0, "")
        self.lanes = {}
        self.references = {}

    def put(self, b, frames):
        with self.lock:
            # UUIDv7 run IDs are ordered. Late old batches must never evict a new run.
            version = (b.generation, b.run_id or "")
            if version < self.version:
                return
            if version != self.version:
                self.version = version
                self.lanes.clear()
                self.references.clear()
            lane = self.lanes.setdefault(b.role, deque(maxlen=4096))
            instant = now()
            for cursor, row in enumerate(frames, b.first):
                if not lane or cursor > lane[-1][0]:
                    lane.append((cursor, instant, row))
                    if not row[7]:
                        self.references.setdefault(b.role, row)

    def get(self, ctx, after, limit):
        with self.lock:
            lane = (
                self.lanes.get(ctx["role"], ())
                if (ctx["generation"], ctx["run_id"] or "") == self.version
                else ()
            )
            items = []
            for record in reversed(lane):
                if len(items) == limit or (after is not None and record[0] <= after):
                    break
                items.append(record)
            items.reverse()
            ref = self.references.get(ctx["role"]) if lane else None
        gap = any(r[0] != p[0] + 1 for p, r in itertools.pairwise(items))
        if after is not None and items:
            gap |= items[0][0] != after + 1
        return {
            **ctx,
            "after": items[-1][0] if items else after or 0,
            "display_gap": gap,
            "received_at": items[-1][1] if items else None,
            "frames": [r[2] for r in items],
            "reference": ref,
        }
