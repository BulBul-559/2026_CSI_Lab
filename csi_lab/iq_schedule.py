"""One immutable, planned station for the CH11 dual-receiver development bench.

This document conveys settings, never a lease or radio authorization. Only an
operator on the bench can supply bindings, inspect boots and arm a single shot.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, FiniteFloat, model_serializer, model_validator

from . import iq_visits, plans
from .hardware.iq_anchor import _schedule
from .http import Body, Label, find, read, require
from .iq_plans import MARKERS
from .layouts import layout_for, layout_hash
from .store import digest, encode

router = APIRouter(prefix="/iq")
Id = Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
MIXED_RX = (["C5", "S31"], ["S31", "C5"])


class Endpoint(Body):
    mac: str = Field(pattern="^[0-9a-f]{12}$")
    site_id: Id
    code: Label
    planned_xyz_m: list[FiniteFloat] = Field(min_length=3, max_length=3)
    reference: Label


class Receiver(Endpoint):
    role: Label


class BenchPlan(Body):
    schema_version: Literal["iq-station/1"]
    plan_version_id: Id
    plan_hash: Hash
    station_id: Id
    ordinal: int = Field(ge=1, le=10000)
    tx: Endpoint
    rx: list[Receiver] = Field(min_length=2, max_length=2)
    tx_model: Literal["C5", "S31"] | None = None
    rx_models: list[Literal["C5", "S31"]] | None = None
    tx_origin: Literal["reference_callback"] | None = None
    center_hz: Literal[2462000000]
    sample_count: Literal[179456]
    rx_lead_us: Literal[100, 500]
    slots_us: list[int] = Field(min_length=1, max_length=2)
    required: Literal["same_event", "aligned"]

    @model_validator(mode="after")
    def check(self):
        _schedule(self.slots_us)
        if (
            len({e.mac for e in [self.tx, *self.rx]}) != 3
            or len({e.role for e in self.rx}) != 2
            or len({e.site_id for e in self.rx}) != 2
        ):
            raise ValueError("双收台架需要三块独立的板和两个不同的 UE 点")
        if self.model_fields_set.intersection({"tx_model", "rx_models"}) and not (
            (self.tx_model == "C5" and self.rx_models in MIXED_RX)
            or (
                self.tx_model == "S31"
                and self.rx_models == ["C5", "C5"]
                and self.tx_origin == "reference_callback"
            )
        ):
            raise ValueError("台架发射与接收板型或参考计时方式不匹配")
        if "tx_origin" in self.model_fields_set:
            if (
                self.tx_model is None
                or self.tx_origin != "reference_callback"
                or self.rx_lead_us != 100
            ):
                raise ValueError(
                    "参考发送回调计时须声明收发板型，接收提前量须为 100 μs"
                )
        elif self.rx_lead_us != 500:
            raise ValueError("未声明回调计时的台架计划要求接收提前 500 μs")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Keep legacy iq-station/1 digests and nested H5 manifests byte-compatible.
        data = handler(self)
        if self.tx_model is None:
            data.pop("tx_model", None)
            data.pop("rx_models", None)
        if self.tx_origin is None:
            data.pop("tx_origin", None)
        return data

    def document(self):
        data = self.model_dump()
        return {"station": data, "sha256": digest(encode(data))}


class BenchDocument(Body):
    station: BenchPlan
    sha256: Hash

    @model_validator(mode="after")
    def check(self):
        if self.station.document()["sha256"] != self.sha256:
            raise ValueError("台架计划摘要不一致，请重新导出")
        return self

    def match(self, plan):
        p = self.station
        if not (
            p.tx.mac == plan["tx"]
            and [r.mac for r in p.rx] == list(plan["rx"])
            and ("tx_model" in plan)
            == ("rx_models" in plan)
            == (p.tx_model is not None)
            and p.tx_model == plan.get("tx_model")
            and p.rx_models == plan.get("rx_models")
            and ("tx_origin" in plan) == (p.tx_origin is not None)
            and p.tx_origin == plan.get("tx_origin")
            and p.center_hz == plan["center_hz"]
            and p.sample_count == plan.get("anchor_pairs", 179456)
            and p.rx_lead_us == plan["rx_lead_us"]
            and _schedule(p.slots_us) == tuple(plan["schedule_us"])
        ):
            raise ValueError("台架参数与已导出的站次不一致")


def _compile(cx, inputs, plan_hash, version, station):
    p, s = inputs["plan"], inputs["schedule"]
    slots = p["tx_slots"]
    cap = p["capture"]
    if (
        p["source"] != "scheduled"
        or p["center_hz"] != 2462000000
        or p["data_path"] != "wired"
        or p["control_path"] != "wired"
        or cap["rounds"] != 1
        or cap["interval"] != "after_drain"
        or p["sync"]["method"] != "radio_ref"
        or s["markers"] != MARKERS
    ):
        raise ValueError("当前台架需要 CH11、有线控制与回读、无线参考、单轮主动测量")
    tx = p["sync"]["leader"]
    if not (
        1 <= len(slots) <= 2
        and len({t["bs"] for t in slots}) == 1
        and all(
            t["device"] == tx
            and t["count"] == 1
            and t["frame"] == "test-he20"
            and not t["jitter_us"]
            for t in slots
        )
    ):
        raise ValueError("台架只允许同一参考板在同一 BS 发射一至两个单帧时隙")
    if len(p["rx"]) != 2:
        raise ValueError("台架需要两块接收板，各接收 179456 对样本")
    starts = [t["start_us"] for t in slots]
    _schedule(starts)
    boards = {b["device_id"]: b for b in s["boards"]}

    def mac(key):
        device = find(cx, "device", key)
        original = boards[key]
        if not original["physical_id"] or any(
            original[k] != device[k] for k in ("physical_id", "model")
        ):
            raise ValueError("计划未锁定板卡身份或绑定已变化，请核对设备后重新制定计划")
        return original["physical_id"]

    job = plans.detail_job(cx, inputs["job_id"])
    layout = layout_for(job)
    if (
        not job["layout_locked"]
        or layout_hash(cx, layout, "tx_site") != inputs["tx_hash"]
        or layout_hash(cx, layout, "location") != inputs["rx_hash"]
        or station["skip_reason"]
    ):
        raise ValueError("点位已变更或本站已跳过，请重新核对")
    points = {r["role"]: r for r in station["rx"]}
    expected = inputs["stations"][station["ordinal"] - 1]["rx"]
    if {role: loc["location_id"] for role, loc in points.items()} != {
        r["role"]: r["location_id"] for r in expected
    }:
        raise ValueError("本站 UE 布置与已发布计划不符")
    by_role = {r["role"]: r for r in p["rx"]}
    if set(points) != set(by_role) or len(expected) != 2:
        raise ValueError("本站接收角色与已发布计划不符")
    # SQL station_rows is sorted by role, not by the published station's order.
    # Mixed receiver models, MACs and locations must move together. Legacy
    # station documents retain the original plan-wide role order and digest.
    tx_model = boards[tx]["model"]
    callback = p["sync"].get("tx_origin") == "reference_callback"
    order = (
        [by_role[item["role"]] for item in expected]
        if tx_model == "C5" or callback
        else p["rx"]
    )
    rx_models = [boards[r["device"]]["model"] for r in order]
    timing = {"rx_lead_us": 500}
    if (tx_model == "C5" and rx_models in MIXED_RX) or (
        callback and tx_model == "S31" and rx_models == ["C5", "C5"]
    ):
        timing = {
            "tx_model": tx_model,
            "rx_models": rx_models,
            "tx_origin": "reference_callback",
            "rx_lead_us": 100,
        }
    elif tx_model != "S31" or rx_models != ["C5", "C5"]:
        raise ValueError("请选择 S31 发、双 C5 收，或 C5 发、C5 和 S31 混合接收")
    bs = find(cx, "tx_site", slots[0]["bs"])
    receivers = []
    for r, model in zip(order, rx_models, strict=True):
        if r["profile"] != f"{model.lower()}-iq8-20m-179456":
            raise ValueError(
                "台架要求每路选择与板型匹配的 20 MSa/s、179456 对 IQ8 档位"
            )
        loc = points[r["role"]]
        receivers.append(
            Receiver(
                mac=mac(r["device"]),
                role=r["role"],
                site_id=loc["location_id"],
                code=loc["code"],
                reference=loc["reference"],
                planned_xyz_m=loc["xyz_m"],
            )
        )
    return BenchPlan(
        schema_version="iq-station/1",
        plan_version_id=version,
        plan_hash=plan_hash,
        station_id=station["station_id"],
        ordinal=station["ordinal"],
        tx=Endpoint(
            mac=mac(tx),
            site_id=bs["tx_site_id"],
            code=bs["code"],
            reference=bs["reference"],
            planned_xyz_m=[bs[k] for k in "xyz"],
        ),
        rx=receivers,
        center_hz=p["center_hz"],
        sample_count=179456,
        slots_us=starts,
        required=p["sync"]["required"],
        **timing,
    )


@router.get("/plans/{plan_id}/bench")
def bench(request: Request, plan_id: str, ordinal: int = Query(1, ge=1, le=10000)):
    with read(request, admin=True) as (cx, _):
        inputs, plan_hash = iq_visits.plan_inputs(cx, plan_id)
        count = len(inputs["stations"])
        selected = plans.station_rows(cx, plan_id, ordinals=[ordinal])
        require(
            len(selected) == 1 and ordinal <= count, 404, "BAD_SITE", "未找到已发布站次"
        )
        try:
            data = _compile(cx, inputs, plan_hash, plan_id, selected[0]).document()
        except ValueError as exc:
            reason = (
                str(exc) if type(exc) is ValueError else "台架计划中的设备或坐标无效"
            )
            return {
                "available": False,
                "reason": reason,
                "stations": count,
                "document": None,
            }
        return {"available": True, "reason": None, "stations": count, "document": data}
