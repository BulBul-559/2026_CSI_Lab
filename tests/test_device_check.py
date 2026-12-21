"""Stage 1. Real Hub/Node HTTP contracts, deterministic board replies."""

from contextlib import ExitStack

import pytest
from test_control import Node, info, info_reply
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_inventory import CACHE, ETH, TX, A
from test_plans import checked, create_plans

from csi_lab.agent import Agent, Rejected
from csi_lab.board_info import parse_info, verify_identity
from csi_lab.store import uid

hub = hub_fixture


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
    for mask in (b"260", b"-252"):
        with pytest.raises(ValueError):
            parse_info(info_reply(1).replace(b"1228 4 ", b"1228 " + mask + b" "), 1)
    assert info(1)["protocols"] == [3] and 4 in info(1)["modes"]
    for stale in (
        None,
        dict(info(1), protocols=[1, 2, 3]),
        dict(info(1), firmware="0.3.0"),
    ):
        with pytest.raises(ValueError, match="升级"):
            verify_identity({"firmware_id": 1}, stale)
    with pytest.raises(ValueError):
        verify_identity({"info": info(1)}, None)
    with pytest.raises(ValueError):
        verify_identity({"info": info(1)}, info(1, "1122334455667788"))


@pytest.mark.parametrize("capability", [None, 2])
def test_incompatible_agent_remains_visible_but_cannot_drive_range(hub, capability):
    with ExitStack() as stack:
        n = Node(hub, stack, "MiniHost", [0, 2], readout=capability)
        report = advertise(n, {**A, "info": info(0)}, {**TX, "info": info(2)})
        assert not report["commands"]
        inventory = checked(hub.get("inventory"))
        node = inventory["nodes"][0]
        assert node["online"] and not node["can_probe"]
        assert "升级" in node["protocol_issue"]
        assert (
            inventory["devices"][0]["links"][0]["protocol_issue"]
            == node["protocol_issue"]
        )
        error = hub.post("sessions/preflight", json=spec(hub)).json()["error"]
        assert error["code"] == "BAD_PROTOCOL"
        assert "MiniHost" in error["message"] and "Agent" in error["message"]
        assert not n.poll()


@pytest.mark.parametrize("reply", [{}, {"readout_protocol": 2}, None])
def test_agent_never_starts_with_unconfirmed_hub(reply):
    def call(path, data):
        assert path == "hello" and data["readout_protocol"] == 3
        if reply is None:
            raise Rejected("hello 422")
        return reply

    with pytest.raises(Rejected, match="升级 Hub"):
        Agent(call, "MiniHost", [], driver=object()).run()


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
        error = preflight().json()["error"]
        assert error["code"] == "BAD_PROTOCOL" and "升级" in error["message"]


def post(hub, url, values):
    return hub.post(url, json=values, headers=headers(uid()))


def test_trial_requires_a_fresh_inspection_from_this_client(hub):
    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2])
        advertise(n, {**A, "info": info(0)}, {**TX, "info": info(2)})
        body = spec(hub)
        pre = checked(post(hub, "sessions/preflight", body))
        args = {**body, "target_count": 1, "kind": "trial"}

        def reject(c, token):
            res = post(c, "checks", {**args, "confirm_trial": token})
            assert (
                res.status_code == 409
                and res.json()["error"]["code"] == "CONFIRM_TRIAL"
            )
            assert not n.poll()

        reject(hub, pre["fingerprint"])
        ro = checked(post(hub, "checks", {**args, "kind": "inspect"}))
        assert ro["profile"]["fingerprint"] == pre["fingerprint"]
        assert ro["fingerprint"] != pre["fingerprint"]
        other = client(hub.app)
        stack.callback(other.close)
        invitation = checked(
            post(hub, "access/invitations", {"name": "PC-A", "kind": "client"})
        )
        auth(other, invitation["code"], "pair")
        reject(other, ro["fingerprint"])
        with hub.app.state.store.transaction(True) as cx:
            cx.execute("UPDATE device_check SET finished_at=finished_at-901000")
        assert checked(hub.get("checks/" + ro["device_check_id"]))["state"] == "expired"
        reject(hub, ro["fingerprint"])
        fresh = checked(post(hub, "checks", {**args, "kind": "inspect"}))
        assert fresh["fingerprint"] != ro["fingerprint"]
        reject(hub, ro["fingerprint"])
        advertise(
            n, {**A, "info": info(0, "1122334455667788")}, {**TX, "info": info(2)}
        )
        reject(hub, fresh["fingerprint"])


@pytest.mark.parametrize("fault", ["busy", "storage"])
def test_task_start_rechecks_critical_conditions(hub, monkeypatch, fault):
    with ExitStack() as stack:
        _, plans = create_plans(hub)
        args = {"task_id": plans[0]["task_id"], "task_version": 2}
        n = Node(hub, stack, "PC-A", [0, 1, 2])
        b = {"firmware_id": 1, "hardware_id": "usb-1", "port": "COM9", "info": info(1)}
        a = {**A, "info": info(0)}
        tx = {**TX, "info": info(2)}
        advertise(n, a, b, tx)
        ro = checked(post(hub, "checks", {**args, "kind": "inspect"}))
        assert ro["can_trial"]
        if fault == "busy":
            advertise(n, {**a, "info": dict(info(0), idle=False)}, b, tx)
            code = "DEVICE_BUSY"
        else:
            monkeypatch.setattr("csi_lab.control.os.access", lambda *_: False)
            code = "STORAGE_UNAVAILABLE"
        assert (
            checked(post(hub, "checks", {**args, "kind": "inspect"}))["state"]
            == "blocked"
        )
        assert post(hub, "sessions", args).json()["error"]["code"] == code
        assert not n.poll()


@pytest.mark.parametrize("receiver", [CACHE, A])
def test_explicit_cache_probe_never_opens_a_live_usb_observation(hub, receiver):
    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2])
        advertise(n, {**receiver, "info": info(0)}, {**TX, "info": info(2)})
        reply = post(hub, "sessions", {**spec(hub), "cache_probe": True})
        if receiver is CACHE:
            assert reply.status_code == 202
            (cmd,) = n.poll()
            assert cmd["type"] == "configure" and not cmd["run_id"]
            assert cmd["payload"]["config"]["rx"][0]["path"] == "cache"
        else:
            assert reply.json()["error"]["code"] == "BAD_PATH"
            assert not n.poll()


def test_cache_is_available_for_checks_but_not_standalone_observation(hub):
    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2])
        advertise(n, {**CACHE, "info": info(0)}, {**TX, "info": info(2)})
        body = spec(hub)
        assert post(hub, "sessions", body).json()["error"]["code"] == "BAD_PATH"
        assert not n.poll()
        wiring = checked(
            post(
                hub,
                "wiring",
                {"name": "USB 接收", "rules": [{"role": "A", "path": "usb"}]},
            )
        )
        body["wiring_id"] = wiring["wiring_id"]
        ro = checked(post(hub, "checks", {**body, "kind": "inspect"}))
        assert ro["can_trial"]
        trial = {**body, "kind": "trial", "confirm_trial": ro["fingerprint"]}
        assert post(hub, "checks", trial).json()["error"]["code"] == "CONFIRM_PATH"
        assert not n.poll()
        trial["confirmed_path"] = ro["fingerprint"]
        key = headers(uid())
        started = hub.post("checks", headers=key, json=trial)
        assert started.status_code == 202
        assert checked(hub.post("checks", headers=key, json=trial)) == started.json()
        assert n.get("trial_prepare")["payload"]["devices"]["A"]["path"] == "cache"


@pytest.mark.parametrize("source", ["preflight", "inspect"])
def test_inspect_does_not_transmit_and_wiring_is_not_binding(hub, source):
    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2])
        body = spec(hub)
        row = checked(post(hub, "checks", {**body, "kind": "inspect"}))
        assert not row["can_trial"] and not n.poll()
        assert row["items"][2]["state"] == "unknown"
        w = checked(
            post(
                hub,
                "wiring",
                {"name": "有线双机", "rules": [{"role": "tx", "path": "ethernet"}]},
            )
        )
        body["wiring_id"] = w["wiring_id"]
        advertise(n, {**A, "info": info(0)}, {**TX, "info": info(2)})
        pre = checked(post(hub, "sessions/preflight", body))
        assert pre["devices"]["tx"]["path"] == "usb"
        assert pre["differences"] == [
            {"role": "tx", "field": "path", "expected": "ethernet", "actual": "usb"}
        ]
        assert post(hub, "sessions", body).json()["error"]["code"] == "CONFIRM_PATH"
        trial = checked(post(hub, "checks", {**body, "kind": "inspect"}))
        assert trial["can_trial"] and not n.poll()
        assert (
            post(
                hub,
                "checks",
                {**body, "kind": "trial", "confirmed_path": trial["fingerprint"]},
            ).status_code
            == 409
        )
        advertise(n, {**A, "port": "COM4", "info": info(0)}, {**TX, "info": info(2)})
        assert (
            post(
                hub, "sessions", {**body, "confirmed_path": pre["fingerprint"]}
            ).json()["error"]["code"]
            == "PATH_CHANGED"
        )
        assert (
            checked(hub.get("checks/" + trial["device_check_id"]))["state"] == "expired"
        )
        new = (
            checked(post(hub, "sessions/preflight", body))
            if source == "preflight"
            else checked(
                post(hub, "checks", {**body, "kind": "inspect", "target_count": 1})
            )
        )
        assert (
            post(
                hub, "sessions", {**body, "confirmed_path": new["fingerprint"]}
            ).status_code
            == 202
        )


@pytest.mark.parametrize(
    "fault,split",
    [
        ("", False),
        ("crc", False),
        ("lost_release", False),
        ("few", False),
        ("", True),
        ("lost_release", True),
        ("stop_timeout", True),
    ],
)
def test_trial_without_package(hub, fault, split):
    import time

    from test_agent import Fake, wait_for

    from csi_lab.agent import Agent
    from csi_lab.frames import Frame

    transmitted = []

    class Driver(Fake):
        def configure(self, p, observation):
            assert not observation
            return super().configure(p, observation)

        def trial_transmit(self, target):
            assert target == 20
            assert "tx" in self.p["assigned_roles"]
            transmitted.append(target)

        def drain(self, c, append, alive):
            assert transmitted == [20] and alive()
            lanes = {}
            for role in c["payload"]["assigned_items"]:
                frames = [
                    Frame(
                        i, i, i * 10000, 0, None, 4, 11, 0, 0, -44, None, bytes(490)
                    ).wire()
                    for i in range(19 if role == "B" and fault == "few" else 22)
                ]
                append({role: frames})
                lanes[role] = {"crc_errors": int(fault == "crc")}
            return lanes

        def release_trial(self, p):
            if fault == "lost_release" and "B" in p["assigned_roles"]:
                raise RuntimeError("没有空闲确认")

    with ExitStack() as stack:
        n = Node(hub, stack, "PC-A", [0, 2] if split else [0, 1, 2])
        boards = [
            {**A, "info": info(0)},
            {"firmware_id": 1, "hardware_id": "usb-1", "port": "COM9", "info": info(1)},
            {**TX, "info": info(2)},
        ]
        local = [boards[0], boards[2]] if split else boards
        hosts = [(n, local)]
        if split:
            remote = Node(hub, stack, "MiniHost", [1])
            hosts.append((remote, [boards[1]]))
        for node, links in hosts:
            advertise(node, *links)
        body = spec(hub)
        body["devices"]["rx"].append(
            {"role": "B", "device_id": devices(hub)[1]["device_id"]}
        )
        ro = checked(post(hub, "checks", {**body, "kind": "inspect"}))
        args = {**body, "kind": "trial", "confirm_trial": ro["fingerprint"]}
        check = checked(post(hub, "checks", args))
        session = checked(hub.get("snapshot"))["session"]
        assert session["device_check_id"] == check["device_check_id"]
        assert session["queue_id"] is None
        previous = checked(hub.get("checks/" + ro["device_check_id"]))
        assert previous["state"] == "expired" and not previous["can_trial"]
        assert post(hub, "sessions", body).status_code == 409
        assert post(hub, "checks", args).status_code == 409
        agents = {}
        for node, links in hosts:
            agent = Agent(
                lambda path, data, method, client=node.c: checked(
                    client.request(method, path, json=data)
                ),
                node.peer["node_id"],
                links,
                driver=Driver(),
            )
            agent.peer = node.peer
            agent.allowed = check["session_id"]
            agent.expires = time.monotonic() + 20
            agents[node] = agent
        url = "checks/" + check["device_check_id"]
        for kind, stage in [
            ("trial_prepare", ""),
            ("trial_tx", "transmit"),
            ("trial_drain", ""),
            ("trial_stop", ""),
        ]:
            for node, agent in agents.items():
                if stage == "transmit" and node is not n:
                    continue
                cmd = node.get(kind, stage)
                assert not cmd["run_id"]
                if kind == "trial_stop" and node is not n and fault == "stop_timeout":
                    assert checked(hub.get(url))["state"] == "stopping"
                    agent.close()
                    with hub.app.state.store.transaction(True) as cx:
                        cx.execute(
                            "UPDATE node_command SET deadline=0 WHERE command_id=?",
                            (cmd["command_id"],),
                        )
                    continue
                agent.perform(cmd, agent.expires)
                node.no = agent.last
        result = wait_for(hub, url, {"passed", "failed", "recovering"})
        interrupted = fault in ("lost_release", "stop_timeout")
        assert result["state"] == (
            "recovering" if interrupted else "failed" if fault else "passed"
        )
        assert all(not a.session and not a.trial for a in agents.values())
        if split and interrupted:
            # Only one host has rescanned. A heartbeat on the other is insufficient.
            advertise(n, *local)
            remote.poll()
            assert checked(hub.get(url))["state"] == "recovering"
            # USB and Ethernet both identify the same S31. No single green
            # route can override a contradictory report from the other one.
            advertise(n, *local, {**ETH, "info": dict(info(2), idle=False)})
            advertise(remote, boards[1])
            assert checked(hub.get(url))["state"] == "recovering"
            assert (
                post(hub, "sessions", body).json()["error"]["code"] == "DEVICE_CONFLICT"
            )
            assert devices(hub)[2]["state"] == "conflict"
            assert "空闲状态" in devices(hub)[2]["conflict_reason"]
            advertise(n, *local, {**ETH, "info": info(2, "fedcba9876543210")})
            assert "启动标识" in devices(hub)[2]["conflict_reason"]
            assert checked(hub.get(url))["state"] == "recovering"
            # Age the remote scan past its own freshness window, while
            # keeping it newer than the interrupted trial and the node online.
            from csi_lab.inventory import LEASE
            from csi_lab.store import now

            stamp = now() - LEASE - 100
            with hub.app.state.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE device_check SET finished_at=? WHERE device_check_id=?",
                    (stamp - 1, check["device_check_id"]),
                )
                cx.execute(
                    "UPDATE node SET capabilities=json_set(capabilities,'$.scanned_at',?) WHERE node_id=?",
                    (stamp, remote.peer["node_id"]),
                )
            remote.poll()
            advertise(n, *local, {**ETH, "info": dict(info(2), uptime_ms=3500)})
            assert checked(hub.get(url))["state"] == "recovering"
            assert post(hub, "sessions", body).json()["error"]["code"] == "RECOVERING"
            advertise(remote, boards[1])
            assert checked(hub.get(url))["state"] == "failed"
            assert checked(post(hub, "checks", {**body, "kind": "inspect"}))[
                "can_trial"
            ]
        elif fault == "lost_release":
            assert post(hub, "sessions", body).json()["error"]["code"] == "RECOVERING"
            old = Node(hub, stack, "MiniHost", [0], readout=None)
            advertise(old, boards[0])
            advertise(n, *boards[1:])
            assert checked(hub.get(url))["state"] == "recovering"
            advertise(n, *boards)
            assert checked(hub.get(url))["state"] == "recovering"
            advertise(old)
            mixed = {**boards[0], "info": dict(info(0), protocols=[1, 2, 3])}
            advertise(n, mixed, *boards[1:])
            assert checked(hub.get(url))["state"] == "recovering"
            advertise(n, *boards)
            assert checked(hub.get(url))["state"] == "failed"
        if not fault:
            assert result["matched"] == 22
            assert post(hub, "checks", args).json()["error"]["code"] == "CONFIRM_TRIAL"
            advertise(n, {**boards[0], "info": info(0, "1122334455667788")}, *local[1:])
            assert checked(hub.get(url))["state"] == "expired"
        with hub.app.state.store.transaction() as cx:
            for table in ("package", "run", "item"):
                assert not cx.execute(f"SELECT 1 FROM {table}").fetchone()
