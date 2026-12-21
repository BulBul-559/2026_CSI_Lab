"""Stage 1. Real Hub/Node HTTP contracts, deterministic board replies."""

from contextlib import ExitStack

import pytest
from test_control import Node
from test_hub import headers
from test_hub import hub as hub_fixture
from test_inventory import ETH, TX, A
from test_plans import checked

from csi_lab.board_info import parse_info, verify_identity
from csi_lab.store import uid

hub = hub_fixture


def info(fid, boot="0011223344556677"):
    return parse_info(
        f"@CAP 1 {fid} 123456789ab{fid} 0.3.0 0011223344556677 {boot} 3456 1 8388608 1228 1 3 3f1ff usb,ethernet,air,cache |Dec 21 2026 10:20:00".encode(),
        fid,
    )


def advertise(node, *boards):
    return checked(
        node.c.post(
            "exchange",
            json={
                **node.peer,
                "last_command_no": node.no,
                "scan": {"devices": list(boards), "trial_protocol": 1},
            },
        )
    )


def devices(hub):
    return checked(hub.get("inventory"))["devices"]


def spec(hub):
    a, _, s = devices(hub)
    return {
        "devices": {
            "tx_device_id": s["device_id"],
            "rx": [{"device_id": a["device_id"], "role": "A"}],
        },
        "option": {"channel": 11, "mode_id": 4},
    }


def test_board_info_compatibility_and_boot():
    assert parse_info(b"", 1) is None
    with pytest.raises(ValueError):
        parse_info(b"@CAP 1 2 invalid", 1)
    assert info(1)["protocols"] == [1] and 4 in info(1)["modes"]
    verify_identity({}, None)
    with pytest.raises(ValueError):
        verify_identity({"info": info(1)}, None)
    with pytest.raises(ValueError):
        verify_identity({"info": info(1)}, info(1, "1122334455667788"))


def test_pin_identity_rename_and_conflict(hub):
    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2])
        a = {**A, "info": info(0)}
        tx = {**TX, "info": info(2)}
        advertise(n, a, tx)
        d = devices(hub)[0]
        payload = {"alias": "窗边参考机", "physical_id": d["physical_id"]}
        url = "devices/" + d["device_id"]
        assert hub.patch(url, json=payload, headers=headers(uid())).status_code == 412
        checked(hub.patch(url, json=payload, headers=headers(uid(), d["version"])))
        assert checked(hub.get("devices"))["items"][0]["label"] == "窗边参考机"

        def preflight():
            return hub.post("sessions/preflight", json=spec(hub))

        first = checked(preflight())["config_hash"]
        advertise(n, {**a, "info": dict(info(0), uptime_ms=9999)}, tx)
        assert checked(preflight())["config_hash"] == first
        advertise(n, {**a, "port": "COM55"}, tx, {**ETH, "info": info(2)})
        assert devices(hub)[0]["alias"] == "窗边参考机"
        assert checked(preflight())["config_hash"] != first
        advertise(n, {**a, "info": dict(info(0), physical_id="123456aaaaaa")}, tx)
        assert devices(hub)[0]["state"] == "conflict"
        assert preflight().json()["error"]["code"] == "DEVICE_CONFLICT"
        advertise(n, a, {**tx, "info": dict(info(2), protocols=[2])})
        assert preflight().json()["error"]["code"] == "BAD_PROTOCOL"
