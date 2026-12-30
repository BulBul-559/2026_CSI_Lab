"""Leased, receive-only IQ snapshots. Retain one reduced preview, never archive."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from time import monotonic

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from . import iq_modes
from .http import (
    Body,
    Change,
    Label,
    Problem,
    command,
    find,
    read,
    require,
    session_key,
    session_token,
)
from .iq_capture import CaptureStopped
from .iq_plans import PROFILES
from .signal.iq import preview
from .signal.iq_receipt import verify_capture
from .store import encode, now, one, rows, uid

router = APIRouter(prefix="/iq/observe")
log = logging.getLogger(__name__)
LEASE_MS = 12_000
ACTIVE = ("queued", "observing", "stopping")


class Prepare(Body):
    device_id: Label
    profile: Label
    center_hz: int
    duration_s: int = Field(ge=1, le=600)


class Start(Body):
    confirmed: bool


class Empty(Body):
    pass


def recover(cx):
    """A previous owner cannot restart a browser job or restore a board on boot."""
    cx.execute("DELETE FROM iq_observation WHERE state='prepared'")
    cx.execute("""UPDATE iq_observation SET state='failed',error='Hub 已重启，请重新核验设备',
      recovery='isolated' WHERE state IN ('queued','observing','stopping')""")


def _finish(cx, key, error, recovery):
    cx.execute(
        """UPDATE iq_observation SET state=?,error=?,recovery=?
      WHERE observation_id=? AND state IN ('queued','observing','stopping')""",
        ("failed" if error else "ended", error, recovery, key),
    )


def _owner(cx, who, key):
    row = one(
        cx,
        "SELECT * FROM iq_observation WHERE observation_id=? AND client_id=? AND operator_id=?",
        key,
        who["client_id"],
        who["operator_id"],
    )
    require(row, 409, "IQ_OBSERVATION_CHANGED", "观测已变更，请刷新")
    return row


def _idle(cx):
    require(
        not iq_modes.active(cx) and not iq_modes._busy(cx),
        409,
        "IQ_BUSY",
        "请先释放采集、观测、队列和切换会话",
    )


def _options(cx, service):
    if service.adapter is None or service.closed.is_set():
        return []
    devices = {
        d["physical_id"]: d
        for d in rows(cx, "SELECT * FROM device WHERE physical_id IS NOT NULL")
    }
    options = []
    for mac, name, hz in service.adapter.choices():
        d = devices.get(mac)
        profile = PROFILES.get(name)
        if (
            d
            and profile
            and profile["model"] == d["model"]
            and hz in profile["center_hz"]
        ):
            options.append(
                {
                    "device_id": d["device_id"],
                    "label": d["alias"] or d["label"],
                    "model": d["model"],
                    "profile": name,
                    "center_hz": hz,
                    "sample_count": profile["sample_count"],
                    "sample_rate_hz": profile["sample_rate_hz"],
                }
            )
    return options


def _preflight(cx, service, device_id, name, hz):
    _idle(cx)
    require(
        any(
            (d["device_id"], d["profile"], d["center_hz"]) == (device_id, name, hz)
            for d in _options(cx, service)
        ),
        409,
        "IQ_UNAVAILABLE",
        "此设备或档位未通过本机有线验收",
    )
    d = find(cx, "device", device_id)
    profile = PROFILES[name]
    try:
        pre = service.adapter.preflight(d, profile, hz)
    except (RuntimeError, ValueError, OSError) as exc:
        raise Problem(409, "IQ_PREFLIGHT", str(exc)[:300] or "有线预检失败") from exc
    require(
        pre["physical_id"] == d["physical_id"]
        and pre["board"] == d["model"]
        and pre["profile"] == name
        and pre["center_hz"] == hz
        and pre["sample_count"] == profile["sample_count"]
        and pre["sample_rate_hz"] == profile["sample_rate_hz"]
        and pre["order"] in ("IQ", "QI")
        and pre["boot_id"]
        and pre["application"] in ("csi", "iq"),
        409,
        "IQ_PREFLIGHT",
        "设备预检结果与观测配置不符",
    )
    return d["version"], pre


def _render(raw, meta, pre, boot):
    proof = verify_capture(
        raw, meta["receipt"], pre["sample_count"], pre["sample_rate_hz"]
    )
    if (
        proof["board"] != pre["board"]
        or meta.get("application") != "iq"
        or not meta.get("boot_id")
        or (boot and meta["boot_id"] != boot)
        or ((meta["boot_id"] == pre["boot_id"]) != (pre["application"] == "iq"))
        or any(
            meta.get(k) != pre[k]
            for k in (
                "physical_id",
                "profile",
                "center_hz",
                "sample_count",
                "sample_rate_hz",
                "order",
            )
        )
    ):
        raise ValueError("观测期间设备、应用或档位已变更")
    picture = preview(raw, pre["sample_rate_hz"], pre["order"])
    picture.update(center_hz=pre["center_hz"], verified=True)
    if not pre["order_verified"]:
        picture["quality"]["warnings"].append("I/Q 顺序未标定，频谱方向仅供参考")
    return picture


class ObservationService:
    def __init__(self, store, adapter=None):
        self.store = store
        self.adapter = adapter
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="iq-observe")
        self.closed = Event()
        self.current = None
        self.latest = None

    def close(self):
        self.closed.set()
        self.pool.shutdown(wait=True)
        self.latest = None

    def submit(self, key, token):
        try:
            self.pool.submit(self._run, key, token)
        except RuntimeError:
            with self.store.transaction(True) as cx:
                _finish(cx, key, "Hub 正在停止", None)

    def _valid(self, restore):
        current = self.current
        if not current or self.closed.is_set():
            return False
        key, token, mac, limit = current
        with self.store.transaction() as cx:
            row = one(
                cx,
                """SELECT a.state,a.deadline,a.lease_until FROM iq_observation a
              JOIN client_session s USING(client_id,operator_id)
              JOIN client c USING(client_id) JOIN operator o USING(operator_id)
              JOIN device d USING(device_id)
              WHERE a.observation_id=? AND a.hub_epoch=? AND d.version=a.device_version
              AND d.physical_id=? AND s.token_hash=? AND s.expires_at>?
              AND c.local AND c.revoked_at IS NULL AND o.active""",
                key,
                self.store.epoch,
                mac,
                token,
                now(),
            )
        if not row or row["state"] not in ("observing", "stopping"):
            return False
        # Continue only the post-drain identity check and safe return once the
        # observation lease ends. The DB reservation still excludes other work.
        if restore:
            return True
        return (
            row["state"] == "observing"
            and monotonic() < limit
            and now() < min(row["deadline"], row["lease_until"])
        )

    def authorized(self):
        return self._valid(False)

    def owns_lease(self):
        return self._valid(True)

    def _run(self, key, token):
        recovery = None
        error = None
        try:
            with self.store.transaction(True) as cx:
                row = one(
                    cx, "SELECT * FROM iq_observation WHERE observation_id=?", key
                )
                if not row or row["state"] != "queued" or self.closed.is_set():
                    _finish(cx, key, None, None)
                    return
                pre = json.loads(row["preflight"])
                self.current = (
                    key,
                    token,
                    pre["physical_id"],
                    monotonic() + row["duration_s"],
                )
                cx.execute(
                    "UPDATE iq_observation SET state='observing' WHERE observation_id=?",
                    (key,),
                )
            if self.authorized():
                recovery = self._listen(key, pre)
        except CaptureStopped as exc:
            recovery = exc.meta.get("recovery")
        except (OSError, RuntimeError, ValueError) as exc:
            error = str(exc)[:300] or "观测失败"
            recovery = getattr(exc, "meta", {}).get("recovery", "isolated")
        except Exception:
            log.exception("IQ observation failed")
            error, recovery = "观测中断，请重新核验设备", "isolated"
        finally:
            self.current = None
        with self.store.transaction(True) as cx:
            _finish(cx, key, error, recovery)

    def _listen(self, key, pre):
        # An expired lease prevents another trigger. Do not truncate a running
        # DMA transfer for a normal stop. Only Hub shutdown forces the read off.
        previous = None
        boot = None
        meta = {}
        with closing(self.adapter.batch(pre, self.closed, 10000)) as stream:
            for index, (raw, meta) in enumerate(stream, 1):
                completed_at = now()
                image = _render(raw, meta, pre, boot)
                boot = meta["boot_id"]
                trigger = meta.get("host_trigger_ns")
                gap = None
                if previous is not None and trigger is not None:
                    gap = round((trigger - previous) / 1e6 - image["duration_ms"], 3)
                    if gap < 0:
                        gap = None
                previous = trigger
                self.latest = (
                    key,
                    {
                        "sequence": index,
                        "completed_at": completed_at,
                        "gap_ms": gap,
                        "drain_ms": meta.get("host_drain_ms"),
                        "preview": image,
                    },
                )
                del raw
        return meta.get("recovery")


@router.get("")
def status(
    request: Request,
    response: Response,
    after: int = Query(0, ge=0),
    picture: bool = True,
):
    """Read only. GET, page reloads and slow clients cannot extend an acquisition."""
    service = request.app.state.iq_observe
    response.headers["Cache-Control"] = "no-store"
    with read(request, admin=True) as (cx, who):
        options = _options(cx, service)
        row = one(
            cx,
            """SELECT observation_id,state,device_id,preflight,duration_s,started_at,lease_until,
           deadline,error,recovery FROM iq_observation WHERE client_id=? AND operator_id=? AND state!='prepared'""",
            who["client_id"],
            who["operator_id"],
        )
    if row:
        row["preflight"] = json.loads(row["preflight"])
        row["sequence"] = 0
        last = service.latest
        if last and last[0] == row["observation_id"]:
            frame = last[1]
            row.update({k: v for k, v in frame.items() if k != "preview"})
            if picture and frame["sequence"] > after:
                row["preview"] = frame["preview"]
    return {"options": options, "observation": row, "server_ms": now()}


@router.post("/prepare")
def prepare(request: Request, body: Prepare):
    service = request.app.state.iq_observe

    def apply(cx, who):
        version, pre = _preflight(
            cx, service, body.device_id, body.profile, body.center_hz
        )
        key = uid()
        expires = now() + 60_000
        cx.execute("DELETE FROM iq_observation")
        cx.execute(
            """INSERT INTO iq_observation(singleton,observation_id,hub_epoch,client_id,operator_id,
           device_id,device_version,preflight,duration_s,state,expires_at)
           VALUES(1,?,?,?,?,?,?,?,?,'prepared',?)""",
            (
                key,
                service.store.epoch,
                who["client_id"],
                who["operator_id"],
                body.device_id,
                version,
                encode(pre),
                body.duration_s,
                expires,
            ),
        )
        return Change(
            "iq.observe_prepared",
            key,
            {"observation_id": key, "preflight": pre, "expires_at": expires},
        )

    return command(request, body, apply, admin=True)


@router.post("/{key}/start")
def start(request: Request, key: str, body: Start):
    service = request.app.state.iq_observe
    created = False

    def apply(cx, who):
        nonlocal created
        require(body.confirmed, 422, "IQ_CONFIRM", "请确认仅接收、不归档")
        row = _owner(cx, who, key)
        require(
            row["state"] == "prepared"
            and row["hub_epoch"] == service.store.epoch
            and now() < row["expires_at"],
            409,
            "IQ_CONFIRM",
            "请重新核验设备",
        )
        pre = json.loads(row["preflight"])
        check = _preflight(
            cx, service, row["device_id"], pre["profile"], pre["center_hz"]
        )
        stamp = now()
        require(
            check == (row["device_version"], pre) and stamp < row["expires_at"],
            409,
            "IQ_CONFIRM",
            "设备状态已变化，请重新核验",
        )
        deadline = stamp + row["duration_s"] * 1000
        cx.execute(
            """UPDATE iq_observation SET state='queued',started_at=?,lease_until=?,deadline=?
            WHERE observation_id=?""",
            (stamp, min(stamp + LEASE_MS, deadline), deadline, key),
        )
        created = True
        return Change(
            "iq.observe_started",
            key,
            {"observation_id": key, "deadline": deadline},
            202,
        )

    reply = command(request, body, apply, admin=True)
    if created:
        service.submit(key, session_key(request, session_token(request)))
    return reply


@router.post("/{key}/lease")
def lease(request: Request, key: str, body: Empty):
    def apply(cx, who):
        row = _owner(cx, who, key)
        stamp = now()
        require(
            row["state"] in ("queued", "observing")
            and row["hub_epoch"] == request.app.state.store.epoch
            and stamp < min(row["deadline"], row["lease_until"]),
            409,
            "IQ_EXPIRED",
            "观测已停止或租约过期",
        )
        until = min(stamp + LEASE_MS, row["deadline"])
        cx.execute(
            "UPDATE iq_observation SET lease_until=? WHERE observation_id=?",
            (until, key),
        )
        return Change("iq.observe_lease", key, {"lease_until": until})

    return command(request, body, apply, admin=True)


@router.post("/{key}/stop")
def stop(request: Request, key: str, body: Empty):
    def apply(cx, who):
        row = _owner(cx, who, key)
        if row["state"] in ACTIVE:
            cx.execute(
                "UPDATE iq_observation SET state='stopping' WHERE observation_id=?",
                (key,),
            )
        return Change("iq.observe_stop", key, {"observation_id": key})

    return command(request, body, apply, admin=True)
