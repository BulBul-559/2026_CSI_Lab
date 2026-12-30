"""Hub ownership of one approved, bounded CH11 radio-reference experiment."""

import shutil

from . import iq_schedule, iq_visits, plans
from .http import Problem, find, require
from .store import encode, now, one

SAMPLE_COUNT = 179456
BYTES = SAMPLE_COUNT * 2 * 2


def _document(cx, service, inputs, plan_hash, station):
    if service.anchor is None or service.stopping.is_set():
        raise ValueError("主动双收未启用。仅限本机开发台架，仍可核对与导出计划")
    if inputs["schedule"]["frequencies_hz"] != [2462000000]:
        raise ValueError("本台架仅允许固定 CH11，不能切换频点")
    plan = iq_schedule._compile(
        cx, inputs, plan_hash, station["plan_version_id"], station
    )
    doc = iq_schedule.BenchDocument.model_validate(plan.document())
    if not service.anchor.supports(doc):
        raise ValueError("本机的双槽固件、控制口或板卡身份不符合该主动计划")
    return doc


def availability(cx, service, inputs, plan_hash, stations, *, admin):
    """Never probe a port or enable the transmitter on a read-only request."""
    p = inputs["plan"]
    extra = {"readout": "anchor", "slots_us": [s["start_us"] for s in p["tx_slots"]]}
    if p["tx_slots"]:
        slot = p["tx_slots"][0]
        tx = find(cx, "device", slot["device"])
        extra.update(
            tx_device_id=tx["device_id"],
            tx_device_name=tx["alias"] or tx["label"],
            tx_site_code=find(cx, "tx_site", slot["bs"])["code"],
        )
    if not admin:
        return "仅 PC-A 本机管理入口可以执行主动测量", extra
    first = next((s for s in stations if not s["skip_reason"]), None)
    if not first:
        return "没有可执行站次", extra
    try:
        _document(cx, service, inputs, plan_hash, first)
    except ValueError as exc:
        return str(exc) if type(exc) is ValueError else "台架计划参数不匹配", extra
    return None, extra


def _board(cx, key):
    row = find(cx, "device", key)
    return {
        "device_id": key,
        "device_name": row["alias"] or row["label"],
        "mac": row["physical_id"],
        "model": row["model"],
        "device_version": row["version"],
    }


def prepare(cx, service, inputs, plan_hash, station, consent, session_version):
    require(
        service.anchor is not None and not service.stopping.is_set(),
        409,
        "IQ_UNAVAILABLE",
        "主动双收未启用。仅限本机开发台架，仍可核对与导出计划",
    )
    require(
        consent is True and type(session_version) is int,
        409,
        "IQ_TX_CONFIRM",
        "请确认允许本次 CH11 参考、标记和计划时隙发射",
    )
    require(
        shutil.disk_usage(service.store.root).free >= BYTES + 64 * 1024 * 1024,
        409,
        "IQ_STORAGE",
        "双路原始段及安全余量所需空间不足",
    )
    try:
        doc = _document(cx, service, inputs, plan_hash, station)
        initial = service.anchor.check(doc)
    except (ValueError, RuntimeError, OSError, TimeoutError) as exc:
        raise Problem(
            409,
            "IQ_UNAVAILABLE",
            "主动双收预检未通过，请核对计划、镜像及三块板的空闲状态",
        ) from exc
    p = inputs["plan"]
    tx = _board(cx, p["sync"]["leader"])
    receivers = {r["role"]: r["device"] for r in p["rx"]}
    lanes = [
        {**_board(cx, receivers[x.role]), "role": x.role, "order": "QI"}
        for x in doc.station.rx
    ]
    primary = lanes[0]
    previous = one(
        cx,
        "SELECT run_id FROM iq_run WHERE station_id=? ORDER BY rowid DESC LIMIT 1",
        station["station_id"],
    )
    # Item IDs are allocated only after the one-use confirmation was consumed.
    pre = {
        "readout": "anchor",
        "initial": initial,
        "experimental": True,
        "profile": "dual-iq8-20m-179456",
        "sample_count": SAMPLE_COUNT,
        "board": primary["model"],
        "physical_id": primary["mac"],
        "center_hz": doc.station.center_hz,
        "sample_rate_hz": 20000000,
        "order": "QI",
        "order_verified": False,
        "silence_verified": False,
        "application": "csi",
        "boot_id": initial["before"][primary["mac"]]["boot"],
    }
    return {
        "session_version": session_version,
        "station": station,
        "plan": p,
        "bench": doc.model_dump(),
        "position_source": "confirmed_plan",
        "job_id": inputs["job_id"],
        "previous_run_id": previous and previous["run_id"],
        "preflight": pre,
        "tx": tx,
        "lanes": lanes,
        "transmission_confirmed": True,
        "model": primary["model"],
        "device_version": primary["device_version"],
        "device_name": " / ".join(x["device_name"] for x in lanes),
    }


def valid(cx, run, token, epoch, *, allow_restore):
    """Check all participants, operator version and frozen plan before each action."""
    snap = run["snapshot"]
    if snap.get("transmission_confirmed") is not True:
        return False
    state = one(
        cx,
        """SELECT r.state FROM iq_run r JOIN client_session s USING(client_id,operator_id)
        JOIN client c USING(client_id) JOIN operator o USING(operator_id)
        WHERE r.run_id=? AND r.hub_epoch=? AND r.deadline>?
        AND s.version=? AND s.token_hash=? AND s.expires_at>?
        AND c.local AND c.revoked_at IS NULL AND o.active""",
        run["run_id"],
        epoch,
        now(),
        snap["session_version"],
        token,
        now(),
    )
    if not state or not (
        state["state"] == "recording"
        or (allow_restore and state["state"] == "stopping")
    ):
        return False
    try:
        if any(
            _board(cx, b["device_id"])
            != {
                k: b[k]
                for k in ("device_id", "device_name", "mac", "model", "device_version")
            }
            for b in [snap["tx"], *snap["lanes"]]
        ):
            return False
        if allow_restore:
            return True
        inputs, plan_hash = iq_visits.plan_inputs(cx, run["plan_version_id"])
        station = plans.station_info(cx, run["station_id"])
        return (
            plan_hash == run["plan_hash"]
            and station["plan_version_id"] == run["plan_version_id"]
            and iq_schedule._compile(
                cx, inputs, plan_hash, run["plan_version_id"], station
            ).document()
            == snap["bench"]
        )
    except (Problem, ValueError):
        return False


def record(service, run):
    from . import iq_anchor_archive

    snap = run["snapshot"]
    doc = iq_schedule.BenchDocument.model_validate(snap["bench"])
    reserved = False

    def reserve(report):
        nonlocal reserved
        if reserved or not service.authorized():
            raise PermissionError("本轮未授权或已经登记")
        evidence = encode({"recovery": "trigger_unconfirmed", "anchor": report})
        with service.store.transaction(True) as cx:
            if (
                cx.execute(
                    """UPDATE iq_run SET recovery=? WHERE run_id=? AND hub_epoch=?
                AND state='recording' AND recovery='{}' AND deadline>?""",
                    (evidence, run["run_id"], service.store.epoch, now()),
                ).rowcount
                != 1
            ):
                raise RuntimeError("无法登记本次发射，已停止")
        reserved = True

    def save(report, payloads):
        if not reserved:
            raise RuntimeError("未找到本轮采样请求")
        iq_anchor_archive.save(service.store, run, report, payloads)

    report = service.anchor.execute(
        doc,
        snap["preflight"]["initial"],
        run_id=run["run_id"],
        authorized=service.authorized,
        owns_lease=service.owns_lease,
        reserve=reserve,
        save=save,
    )
    error, recovery = iq_anchor_archive.outcome(service.store, run, report)
    if not error and (not reserved or not service.authorized()):
        return "IQ_LEASE_LOST", recovery
    return error, recovery
