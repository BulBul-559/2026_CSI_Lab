"""CSI Agent and local IQ service synchronisation. No actual port or network."""

import json
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_hub import hub as hub_fixture
from test_iq_local import BOOT, CSI, IQ, MAC, UART
from test_nodes import invite
from test_plans import checked

from csi_lab import agent, board, board_info, iq_local, nodes
from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.store import uid

hub = hub_fixture


def check(fid=0, state="unknown"):
    serial = next(s for s, i in board_info.SERIALS.items() if i == fid)
    return {"serial": serial, "csi_elf": CSI, "mac": MAC, "state": state}


def test_process_exclusion_releases_after_owner_exit():
    epoch = uid()
    hub_lock = PortGuard(epoch)
    script = (
        "from csi_lab.hardware.port_guard import PortGuard; "
        f"print(PortGuard({epoch!r}).acquire(timeout=0))"
    )

    def other():
        return subprocess.check_output(
            [sys.executable, "-B", "-c", script], text=True
        ).strip()

    with hub_lock:
        assert other() == "False"
    assert other() == "True"
    with hub_lock:
        assert not PortGuard(epoch).acquire(timeout=0)


@pytest.mark.parametrize(
    ("fid", "rate", "cmd"), [(0, 4000000, b"MINFO\n"), (2, 921600, b"\nMINFO\n")]
)
def test_enrolled_usb_never_receives_csi_before_attestation(
    monkeypatch, fid, rate, cmd
):
    record = check(fid)
    port = SimpleNamespace(serial_number=record["serial"], device="fake")
    monkeypatch.setattr(board_info.list_ports, "comports", lambda: [port])

    def fail(*args):
        raise AssertionError(args)

    monkeypatch.setattr(board_info, "open_port", fail)
    assert board_info.unavailable_csi([{**record, "state": "blocked"}]) == {fid}
    assert board_info.unavailable_csi([{**record, "serial": "unrelated"}]) == set()
    for response, expected in [
        (b"", {fid}),
        (f"@MODE 1 {MAC} {BOOT} iq {IQ} {CSI} valid 1 -\n".encode(), {fid}),
        (f"@MODE 1 {MAC} {BOOT} csi {CSI} {IQ} pending 1 -\n".encode(), {fid}),
        (f"@MODE 1 {MAC} {BOOT} csi {CSI} {IQ} valid 1 -\n".encode(), set()),
    ]:
        uart = UART(response)

        def opener(path, baud, fake=uart):
            assert path == port.device and baud == rate
            return fake

        monkeypatch.setattr(board_info, "open_port", opener)
        assert board_info.unavailable_csi([record]) == expected
        assert uart.writes == [cmd] and uart.closed


def test_guard_brackets_both_presence_and_inventory_and_excludes_ethernet(monkeypatch):
    epoch = uid()
    calls = []
    lock = PortGuard(epoch)

    def on_gate(path, data):
        assert path == "scan-gate" and data["purpose"] == "idle"
        assert not lock.acquire(timeout=0)
        calls.append(path)
        return {"pause": False, "checks": [check(2, "blocked")]}

    monkeypatch.setattr(board_info.list_ports, "comports", list)
    monkeypatch.setattr(
        board, "ethernet_status", lambda: pytest.fail("sent INFO to IQ Ethernet")
    )
    args = agent.parse_args(
        ["--url", "https://localhost", "--name", "test", "--all-boards", "--auto-paths"]
    )

    def marked(*args):
        assert not lock.acquire(timeout=0)
        calls.append("probe")
        return []

    worker = agent.Agent(
        on_gate,
        "local",
        [],
        scanner=lambda blocked: agent._scan_links(args, blocked),
        probe=marked,
        describe=marked,
    )
    worker.scan_guard = PortGuard(epoch)
    with lock:
        worker._idle_scan({})
        assert not calls
    worker._idle_scan({"accept_presence": True, "board_info": 1})
    assert calls == ["scan-gate", "probe", "probe"]
    assert worker.scan["devices"] == []
    assert args.ids == [0, 1, 2]
    with lock:
        assert not worker.scan_guard.acquire(timeout=0)


def test_paused_scan_cannot_touch_legacy_or_iq_devices():
    worker = agent.Agent(
        lambda *_: {"pause": True},
        "local",
        [],
        scanner=lambda: pytest.fail("scan during IQ"),
    )
    worker.scan_guard = PortGuard(uid())
    worker._idle_scan({})
    assert worker.scan is None
    with pytest.raises(agent.Rejected, match="IQ"):
        worker.process(
            {"type": "configure", "payload": {"config_hash": "x", "frame_epoch": 2}}, 0
        )


def test_hub_grants_only_authenticated_idle_agents(hub, tmp_path):
    store = hub.app.state.store
    cfg = tmp_path / "bindings.json"
    cfg.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "devices": [
                    {
                        "model": "C5",
                        "mac": MAC,
                        "serial": check()["serial"],
                        "csi_elf": CSI,
                        "iq_elf": IQ,
                    }
                ],
            }
        )
    )
    with (
        closing(iq_local.local_service(store, cfg)) as service,
        TestClient(nodes.node_app(store), base_url="https://localhost/node/v1/") as c,
    ):
        creds = checked(
            c.post(
                "pair",
                json={"name": "MiniHost", "protocol": 1, "code": invite(hub, "node")},
            )
        )
        c.headers["Authorization"] = "Bearer " + creds["token"]
        peer = {"node_id": creds["node_id"], "node_instance_id": "instance"}
        info = checked(
            c.post(
                "hello", json={**peer, "devices": [], "protocol": 1, "driver": "test"}
            )
        )
        assert info["scan_guard"] == 1 and not info["accept_scan"]
        body = {**peer, "hub_epoch": store.epoch, "purpose": "idle"}
        assert (
            c.post("scan-gate", json={**body, "hub_epoch": "stale"}).status_code == 409
        )

        def gate():
            return checked(c.post("scan-gate", json=body))

        assert gate() == {"pause": False, "checks": [check()]}
        service.transport.observed[MAC] = ModeInfo.parse(
            f"@MODE 1 {MAC} {BOOT} iq {IQ} {CSI} valid 1 -\n".encode()
        )
        assert gate()["checks"] == [check(0, "blocked")]
        with store.transaction(True) as cx:
            cx.execute(
                """INSERT INTO mode_operation(operation_id,hub_epoch,generation,client_id,
               operator_id,request_hash,targets,state,created_at,updated_at,deadline)
               SELECT 'test',?,1,client_id,operator_id,'a','[]','switching',0,0,0
               FROM client_session LIMIT 1""",
                (store.epoch,),
            )
        assert gate() == {"pause": True}
        with store.transaction(True) as cx:
            cx.execute("UPDATE mode_operation SET state='completed'")
            cx.execute(
                """INSERT INTO iq_observation(singleton,observation_id,hub_epoch,
            client_id,operator_id,device_id,device_version,preflight,duration_s,state,expires_at)
            SELECT 1,'test',?,client_id,operator_id,device_id,1,'{}',60,'stopping',0
            FROM client_session CROSS JOIN device LIMIT 1""",
                (store.epoch,),
            )
        assert gate() == {"pause": True}
        with store.transaction(True) as cx:
            cx.execute("UPDATE iq_observation SET state='ended'")
        assert gate()["checks"] == [check(0, "blocked")]
