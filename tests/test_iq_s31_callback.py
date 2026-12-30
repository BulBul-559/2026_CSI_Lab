"""Explicit S31 reference-callback timing through the published station and UART."""

from contextlib import closing
from copy import deepcopy

import pytest
from test_hub import hub as hub_fixture
from test_iq_capture_anchor import Lab
from test_iq_plans import PREVIEW, publish
from test_iq_schedule import mixed, setup, url
from test_layouts import rejected
from test_plans import checked

from csi_lab.hardware.iq_anchor import receiver_models
from csi_lab.iq_capture_anchor import quiet_plan
from csi_lab.iq_schedule import BenchDocument
from csi_lab.store import digest, encode

hub = hub_fixture


def test_callback_is_opt_in_and_bound_to_every_receiver(hub):
    _, body = setup(hub)
    legacy = checked(hub.post(PREVIEW, json=body))
    body["plan"]["sync"]["tx_origin"] = "reference_callback"
    current = checked(hub.post(PREVIEW, json=body))
    assert current["plan_hash"] != legacy["plan_hash"]
    record = publish(hub, body)
    doc = checked(hub.get(url(record)))["document"]
    plan = quiet_plan(doc)
    assert plan["tx_model"] == "S31"
    assert plan["rx_models"] == ["C5", "C5"]
    assert plan["rx_lead_us"] == 100 and plan["tx_origin"] == "reference_callback"
    for delta in (
        {"tx_origin": None},
        {"rx_lead_us": 500},
        {"rx_models": ["S31", "C5"]},
        {"tx_model": "C5"},
        {"rx_models": None},
        {"tx_model": None},
    ):
        station = {**doc["station"], **delta}
        with pytest.raises(ValueError):
            BenchDocument.model_validate(
                {"station": station, "sha256": digest(encode(station))}
            )
    for delta in (
        {"tx_model": "C5"},
        {"rx_lead_us": 0},
        {"tx_origin": None},
        {"anchor_pairs": 163840},
    ):
        with pytest.raises(ValueError):
            receiver_models({**plan, **delta})


def test_invalid_callback_never_falls_back(hub):
    _, body = setup(hub)
    plan = body["plan"]
    plan["sync"]["tx_origin"] = "reference_callback"
    for key, index, change in [
        ("sync", None, {"tx_origin": None}),
        ("capture", None, {"rounds": 2}),
        ("tx_slots", 0, {"start_us": 1900}),
        ("tx_slots", 0, {"jitter_us": 1}),
    ]:
        altered = deepcopy(body)
        target = altered["plan"][key]
        (target if index is None else target[index]).update(change)
        rejected(hub.post(PREVIEW, json=altered), 422, "IQ_TX_ORIGIN")


def test_mixed_plan_keeps_its_own_automatic_timing(hub):
    _, body = mixed(hub)
    body["plan"]["sync"]["tx_origin"] = "reference_callback"
    rejected(hub.post(PREVIEW, json=body), 422, "IQ_TX_ORIGIN")


def test_preflight_rejects_non_he20_before_switch():
    with closing(Lab(("S31", "C5", "C5"))) as rig:
        station = {
            **rig.doc.station.model_dump(),
            "tx_model": "S31",
            "rx_models": ["C5", "C5"],
            "tx_origin": "reference_callback",
            "rx_lead_us": 100,
        }
        doc = BenchDocument.model_validate(
            {"station": station, "sha256": digest(encode(station))}
        )
        rig.tx.ready = rig.tx.ready.replace(" 71 ", " 7 ")
        with pytest.raises(ValueError, match="S31.*HE20"):
            rig.adapter.check(doc)
        assert not rig.reserved and all(
            c in {"MINFO", "ISTAT", "IREADY"} for _, c in rig.history
        )
