"""Planner → detached, one-shot dual bench. No serial ports and no RF."""

import json

import pytest
from test_hub import hub as hub_fixture
from test_iq_anchor_cli import Wire, scheduled
from test_iq_plans import device_ids, experiment, publish
from test_plans import checked

from csi_lab.iq_schedule import BenchDocument
from csi_lab.store import digest, encode
from tools.acceptance import iq_anchor, iq_pair_h5
from tools.acceptance.iq_build_bench import PRIORITY_TAIL

hub = hub_fixture


def setup(hub, *, bind=True):
    w = Wire()
    tx, a, b = w.boards
    if bind:
        with hub.app.state.store.transaction(True) as cx:
            cx.executemany(
                "UPDATE device SET physical_id=? WHERE firmware_id=?",
                [(a, 0), (b, 1), (tx, 2)],
            )
    body = experiment(hub, "scheduled")
    p = body["plan"]
    ids = device_ids(hub)
    p["capture"]["rounds"] = 1
    p["sync"]["leader"] = ids[2]
    bs = p["tx_slots"][0]["bs"]
    for slot in p["tx_slots"]:
        slot.update(device=ids[2], bs=bs)
    locs = checked(hub.get("jobs/" + body["job_id"] + "/locations"))["items"]
    p["rx"] = [
        {
            "role": f"R{i + 1}",
            "device": ids[i],
            "profile": "c5-iq8-20m-179456",
            "location": loc["location_id"],
        }
        for i, loc in enumerate(locs)
    ]
    return w, body


def url(record):
    return "iq/plans/" + record["plan_version_id"] + "/bench"


def test_published_to_bench(hub, tmp_path):
    w, body = setup(hub)
    rx = body["plan"]["rx"]
    body["stations"] = [
        {
            "rx": [
                {"role": r["role"], "location_id": loc["location"]}
                for r, loc in zip(rx, places, strict=True)
            ]
        }
        for places in (rx, rx[::-1])
    ]
    record = publish(hub, body)
    for ordinal in (1, 2):
        response = checked(hub.get(url(record), params={"ordinal": ordinal}))
        assert response["available"] and response["stations"] == 2, response
        doc = response["document"]
        s = doc["station"]
        assert (
            s["ordinal"] == ordinal
            and s["station_id"] == record["station_ids"][ordinal - 1]
        )
        assert s["rx"][0]["site_id"] == rx[ordinal - 1]["location"]
    assert hub.get(url(record), params={"ordinal": 3}).status_code == 404
    assert {"tx_model", "rx_models", "tx_origin"}.isdisjoint(s)
    assert s["rx_lead_us"] == 500
    assert digest(encode(s)) == doc["sha256"]
    assert BenchDocument.model_validate(doc).model_dump() == doc
    for nulls in (
        {"tx_model": None},
        {"rx_models": None},
        {"tx_model": None, "rx_models": None},
        {"tx_origin": None},
        {"rx_lead_us": 100},
        {"rx_lead_us": 100, "tx_origin": "reference_callback"},
    ):
        wrong = {**s, **nulls}
        with pytest.raises(ValueError):
            BenchDocument.model_validate(
                {"station": wrong, "sha256": digest(encode(wrong))}
            )
    # Browser JSON round trip changes e.g. 1.0 into 1.
    path = tmp_path / "station.json"
    path.write_text(json.dumps(doc).replace(".0,", ",").replace(".0]", "]"))
    unbound = scheduled(w, tmp_path)
    w.boards[unbound["tx"]].model = "S31"
    c5 = tmp_path / "c5-pair.json"
    pair = json.loads(c5.read_bytes())
    (tmp_path / "s31-pair.json").write_text(json.dumps({**pair, "target": "s31"}))
    with pytest.raises(ValueError, match="镜像"):
        iq_anchor.from_station(w, path, tmp_path)
    c5.write_text(
        json.dumps(
            {
                **pair,
                "priority_plan": True,
                "trace_plan": True,
                "anchor_ninth_pairs": 8640,
                "anchor_tail": PRIORITY_TAIL,
            }
        )
    )
    plan = iq_anchor.from_station(w, path, tmp_path)
    assert plan["rx"] == unbound["rx"] and plan["tx"] == unbound["tx"]
    assert plan["rx_lead_us"] == 500 and plan["schedule_us"] == (
        1000,
        2000,
        3500,
        4500,
        7000,
    )
    assert plan["published"]["station"]["plan_hash"] == record["plan_hash"]
    assert w.history == [] and w.messages == []
    parsed = json.loads(json.dumps(plan))
    assert iq_pair_h5._plan(parsed) == parsed
    with pytest.raises(ValueError):
        iq_pair_h5._plan({**parsed, "tx_origin": "reference_callback"})
    with pytest.raises(ValueError):
        iq_pair_h5._plan({**parsed, "rx": plan["rx"][::-1]})
    s["slots_us"] = [2200]
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="摘要不一致"):
        iq_anchor.from_station(w, path, tmp_path)
    s["port"] = "COM123"
    with pytest.raises(ValueError):
        BenchDocument.model_validate(doc)
    assert w.history == [] and w.messages == []
    with hub.app.state.store.transaction(True) as cx:
        cx.execute("UPDATE device SET physical_id=NULL WHERE firmware_id=1")
    changed = checked(hub.get(url(record)))
    assert not changed["available"] and changed["document"] is None


def mixed(hub):
    wire, body = setup(hub)
    p = body["plan"]
    tx, other, s31 = device_ids(hub)
    p["sync"]["leader"] = tx
    for slot in p["tx_slots"]:
        slot["device"] = tx
    first, second = p["rx"]
    first.update(device=other)
    second.update(device=s31, profile="s31-iq8-20m-179456")
    return wire, body


def test_mixed_document_requires_matching_timing_and_models(hub):
    _, body = mixed(hub)
    doc = checked(hub.get(url(publish(hub, body))))["document"]
    station = doc["station"]
    assert station["tx_origin"] == "reference_callback" and station["rx_lead_us"] == 100
    # A change of order without re-exporting must invalidate the digest.
    with pytest.raises(ValueError, match="摘要不一致"):
        BenchDocument.model_validate(
            {**doc, "station": {**station, "rx_models": station["rx_models"][::-1]}}
        )
    # A fresh digest also cannot authorize an unsupported timing combination.
    for changed in (
        {"rx_models": ["C5", "C5"]},
        {"rx_models": ["S31", "S31"]},
        {"rx_models": ["S31"]},
        {"tx_model": "S31"},
        {"tx_model": None},
        {"tx_origin": None},
        {"tx_origin": "submit"},
        {"rx_lead_us": 500},
    ):
        altered = {**station, **changed}
        with pytest.raises(ValueError):
            BenchDocument.model_validate(
                {"station": altered, "sha256": digest(encode(altered))}
            )
    without_origin = {k: v for k, v in station.items() if k != "tx_origin"}
    with pytest.raises(ValueError):
        BenchDocument.model_validate(
            {"station": without_origin, "sha256": digest(encode(without_origin))}
        )


@pytest.mark.parametrize("slots", [1, 2])
def test_mixed_station_order_and_model_binding(hub, tmp_path, slots):
    w, body = mixed(hub)
    s31, tx, c5 = w.boards
    scheduled(w, tmp_path)
    c5_path = tmp_path / "c5-pair.json"
    pair = json.loads(c5_path.read_bytes())
    pair["csi"]["commands"].extend(["@IPREPC ", "@IREADY "])
    c5_path.write_text(
        json.dumps(
            {
                **pair,
                "priority_plan": True,
                "trace_plan": True,
                "anchor_ninth_pairs": 8640,
                "anchor_tail": PRIORITY_TAIL,
            }
        )
    )
    w.boards[s31].model = "S31"
    w.boards[s31].iq_reset = "uart_rts"
    (tmp_path / "s31-pair.json").write_text(
        json.dumps({**pair, "target": "s31", "s31_rx_bench": True})
    )
    p = body["plan"]
    p["tx_slots"] = p["tx_slots"][:slots]
    roles = p["rx"]
    body["stations"] = [
        {
            "rx": [
                {"role": r["role"], "location_id": loc["location"]}
                for r, loc in zip(order, roles, strict=True)
            ]
        }
        for order in (roles, roles[::-1])
    ]
    record = publish(hub, body)
    for ordinal in [1, 2]:
        response = checked(hub.get(url(record), params={"ordinal": ordinal}))
        assert response["available"] and response["stations"] == 2, response
        doc = response["document"]
        station = doc["station"]
        assert station["schema_version"] == "iq-station/1"
        assert station["station_id"] == record["station_ids"][ordinal - 1]
        assert station["tx_model"] == "C5" and station["tx"]["mac"] == tx
        models = ["C5", "S31"] if ordinal == 1 else ["S31", "C5"]
        macs = [c5, s31] if ordinal == 1 else [s31, c5]
        assert station["rx_models"] == models
        assert (
            station["rx_lead_us"] == 100
            and station["tx_origin"] == "reference_callback"
        )
        assert [r["mac"] for r in station["rx"]] == macs
        assert [r["role"] for r in station["rx"]] == [
            r["role"] for r in body["stations"][ordinal - 1]["rx"]
        ]
        assert [r["site_id"] for r in station["rx"]] == [r["location"] for r in roles]
        assert station["slots_us"] == [2000, 4500][:slots]
        assert digest(encode(station)) == doc["sha256"]
        validated = BenchDocument.model_validate_json(json.dumps(doc))
        assert validated.model_dump() == doc
        path = tmp_path / f"station-{ordinal}.json"
        path.write_text(json.dumps(doc))
        plan = iq_anchor.from_station(w, path, tmp_path)
        assert plan["tx"] == tx and plan["rx"] == macs and plan["rx_models"] == models
        assert plan["tx_origin"] == "reference_callback"
        assert plan["rx_lead_us"] == 100 and plan["schedule_us"] == (
            1000,
            2000,
            3500,
            4500 if slots == 2 else 0,
            7000,
        )
        assert iq_anchor.receiver_models(plan) == tuple(models)
        parsed = json.loads(json.dumps(plan))
        assert iq_pair_h5._plan(parsed) == parsed
        with pytest.raises(ValueError):
            iq_pair_h5._plan({**parsed, "rx_models": models[::-1]})
        with pytest.raises(ValueError):
            iq_pair_h5._plan({**parsed, "tx_origin": "submit"})
        with pytest.raises(ValueError):
            iq_pair_h5._plan({k: v for k, v in parsed.items() if k != "tx_origin"})
        validated.match(plan)
        for changed in (
            {"rx": macs[::-1]},
            {"rx_models": models[::-1]},
            {"tx_model": "S31"},
            {"rx_models": None},
            {"rx_lead_us": 0},
            {"rx_lead_us": 500},
            {"tx_origin": None},
            {"anchor_pairs": 163840},
        ):
            with pytest.raises(ValueError):
                validated.match({**plan, **changed})
        with pytest.raises(ValueError):
            validated.match({k: v for k, v in plan.items() if k != "tx_origin"})
        with pytest.raises(ValueError):
            validated.match(
                {k: v for k, v in plan.items() if k not in ("tx_model", "rx_models")}
            )
        # The prior mixed format used submission time and 500 µs. Never
        # silently rewrite its timing, including the copy embedded in H5.
        legacy = {**station, "rx_lead_us": 500}
        del legacy["tx_origin"]
        old_doc = {"station": legacy, "sha256": digest(encode(legacy))}
        assert BenchDocument.model_validate(old_doc).model_dump() == old_doc
        legacy_path = tmp_path / f"legacy-{ordinal}.json"
        legacy_path.write_text(json.dumps(old_doc))
        old = iq_anchor.from_station(w, legacy_path, tmp_path)
        assert old["rx_lead_us"] == 500 and "tx_origin" not in old
        old_plan = json.loads(json.dumps(old))
        assert iq_pair_h5._plan(old_plan) == old_plan
        with pytest.raises(ValueError):
            validated.match(old)
        with pytest.raises(ValueError):
            BenchDocument.model_validate(old_doc).match(plan)
    c5_report = json.loads(c5_path.read_bytes())
    c5_report["csi"]["commands"].remove("@IPREPC ")
    c5_path.write_text(json.dumps(c5_report))
    with pytest.raises(ValueError):
        iq_anchor.from_station(w, path, tmp_path)
    c5_report["csi"]["commands"].append("@IPREPC ")
    c5_path.write_text(json.dumps(c5_report))
    w.boards[s31].iq_reset = "software"
    with pytest.raises(ValueError, match="RTS"):
        iq_anchor.from_station(w, path, tmp_path)
    assert w.history == [] and w.messages == []


@pytest.mark.parametrize(
    "case", ["long", "changed", "repeat", "third_model", "other_reference"]
)
def test_mixed_unavailable_on_unsupported_station(hub, case):
    w, body = mixed(hub)
    p = body["plan"]
    if case == "long":
        p["rx"][1]["profile"] = "s31-iq8-20m-8257536"
    elif case == "repeat":
        p["capture"]["rounds"] = 2
    elif case == "third_model":
        with hub.app.state.store.transaction(True) as cx:
            cx.execute("UPDATE device SET model='C5' WHERE firmware_id=2")
        p["rx"][1]["profile"] = "c5-iq8-20m-179456"
    elif case == "other_reference":
        p["rx"].pop()
        p["sync"]["leader"] = device_ids(hub)[2]
    record = publish(hub, body)
    if case == "changed":
        with hub.app.state.store.transaction(True) as cx:
            cx.execute(
                "UPDATE device SET physical_id='01000000000f' WHERE firmware_id=2"
            )
    response = checked(hub.get(url(record)))
    assert (
        not response["available"]
        and response["reason"]
        and response["document"] is None
    )
    assert w.history == [] and w.messages == []


@pytest.mark.parametrize(
    "case", ["identity", "frequency", "gap", "multi", "listen", "repeats"]
)
def test_unsupported_plans_stay_planning_only(hub, case):
    if case == "listen":
        w, body = Wire(), experiment(hub)
    else:
        w, body = setup(hub, bind=case != "identity")
    p = body["plan"]
    if case == "frequency":
        p["center_hz"] = 2412000000
    elif case == "gap":
        p["tx_slots"][0]["start_us"] = 1600
    elif case == "multi":
        p["capture"]["rounds"] = 2
    elif case == "repeats":
        p["tx_slots"][0].update(count=2, spacing_us=500)
    response = checked(hub.get(url(publish(hub, body))))
    assert (
        not response["available"]
        and response["reason"]
        and response["document"] is None
    )
    assert w.history == [] and w.messages == []
