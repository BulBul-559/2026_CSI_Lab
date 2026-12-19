import shutil
import socket
import ssl
import subprocess
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_recording import Bench

from csi_lab.app import create_app
from csi_lab.frames import Frame, pack
from csi_lab.listeners import attach
from csi_lab.nodes import node_app
from csi_lab.store import digest, now

hub = hub_fixture


def invite(c, kind):
    return checked(
        c.post(
            "access/invitations",
            json={"kind": kind, "name": "MiniHost"},
            headers=headers("invite"),
        )
    )["code"]


def protocol(hub, node):
    data = {"name": "MiniHost", "code": invite(hub, "node"), "protocol": 1}
    assert (
        hub.post("access/pair", json={"code": data["code"], "name": "fake"}).status_code
        == 403
    )
    assert (
        node.post(
            "pair", json=data, headers={"origin": "https://localhost"}
        ).status_code
        == 403
    )
    assert (
        node.post("pair", json=data, headers={"cookie": "lab_session=foo"}).status_code
        == 403
    )
    cred = checked(node.post("pair", json=data))
    assert node.post("pair", json=data).status_code == 403
    hello = {
        "node_id": cred["node_id"],
        "node_instance_id": "instance1",
        "protocol": 1,
        "driver": "test",
        "devices": [{"firmware_id": 0, "hardware_id": "fake", "port": "COM_A"}],
    }
    assert node.post("hello", json=hello).status_code == 401
    node.headers["Authorization"] = "Bearer " + cred["token"]
    info = checked(node.post("hello", json=hello))
    assert (
        node.post("hello", json={**hello, "node_instance_id": "other"}).status_code
        == 409
    )
    ping = {
        "hub_epoch": info["hub_epoch"],
        "node_id": cred["node_id"],
        "node_instance_id": "instance1",
        "last_command_no": 0,
    }
    assert node.post("exchange", json={**ping, "hub_epoch": "old"}).status_code == 409
    assert checked(node.post("exchange", json=ping))["commands"] == []
    assert not checked(hub.get("snapshot"))["nodes"][0].get("token_hash")
    item = checked(hub.get("nodes"))["items"][0]
    assert item["online"] and item["devices"][0]["port"] == "COM_A"
    checked(
        hub.post(
            "nodes/" + cred["node_id"] + "/revoke",
            json={"reason": "done"},
            headers=headers("revoke", item["version"]),
        )
    )
    assert node.post("exchange", json=ping).status_code == 401


def test_node_identity(hub):
    with TestClient(
        node_app(hub.app.state.store), base_url="https://localhost/node/v1/"
    ) as node:
        protocol(hub, node)


def test_bound_upload(hub):
    b = Bench(hub)
    b.start()
    b.trigger()
    with b.store.transaction(True) as cx:
        cx.execute("UPDATE node SET last_seen_at=?", (now(),))
        cx.execute(
            "UPDATE node SET token_hash=? WHERE node_id='A'", (digest("test-node-a"),)
        )
    with TestClient(node_app(b.store), base_url="https://localhost/node/v1/") as node:
        node.headers.update(
            {
                "Authorization": "Bearer test-node-a",
                "X-Node-Instance": "A",
                "X-Hub-Epoch": b.store.epoch,
                "X-Package-ID": b.pid,
                "X-Generation": "1",
                "X-Session-ID": b.session,
                "X-Frame-Epoch": str(b.epoch),
            }
        )
        chunk = pack([Frame(0, 1, 12, 0, None, 4, 1, 0, 0, -56, None, bytes(490))])
        h = {
            "content-type": "application/octet-stream",
            "X-Content-SHA256": sha256(chunk).hexdigest(),
        }
        path = f"runs/{b.key}/items/{b.items['A']}/"
        route = path + "chunks/0"
        assert (
            node.put(
                route.replace(b.items["A"], b.items["B"]), headers=h, content=chunk
            ).status_code
            == 403
        )
        assert (
            node.put(route.replace(b.key, "bad"), headers=h, content=chunk).status_code
            == 403
        )
        assert (
            node.put(
                route, headers={**h, "X-Frame-Epoch": "0"}, content=chunk
            ).status_code
            == 403
        )
        for _ in range(2):
            assert (
                checked(node.put(route, headers=h, content=chunk))["committed_records"]
                == 1
            )
        assert checked(
            node.put(
                path + "end",
                json={
                    "chunk_count": 1,
                    "record_count": 1,
                    "last_seq": 1,
                    "last_tx_us": 12,
                    "drops": 0,
                    "crc_errors": 0,
                    "end_reason": "complete",
                },
            )
        )["sealed"]
        assert (
            hub.post(
                "nodes/A/revoke", headers=headers("active"), json={"reason": "test"}
            ).status_code
            == 409
        )
        checked(
            hub.post(
                "nodes/A/revoke",
                headers=headers("confirmed"),
                json={"reason": "test", "interrupt": True},
            )
        )
        assert node.put(route, headers=h, content=chunk).status_code == 401


@pytest.mark.skipif(not shutil.which("openssl"), reason="local OpenSSL required")
def test_tls(tmp_path):
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    config = tmp_path / "config.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-config",
            str(config),
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-days",
            "1",
        ],
        check=True,
        capture_output=True,
    )
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        web, wire = a.getsockname()[1], b.getsockname()[1]
    app = create_app(tmp_path / "hub", "first")
    attach(app, address="127.0.0.1", cert=cert, key=key, node_port=wire, web_port=web)
    ctx = ssl.create_default_context(cafile=str(cert))
    with (
        client(app) as c,
        httpx.Client(
            base_url=f"https://127.0.0.1:{wire}/node/v1/", verify=ctx, trust_env=False
        ) as node,
        httpx.Client(
            base_url=f"https://127.0.0.1:{web}/api/v1/", verify=ctx, trust_env=False
        ) as phone,
    ):
        auth(c)
        protocol(c, node)
        assert phone.post(
            f"https://127.0.0.1:{web}/node/v1/hello", json={}
        ).status_code in (404, 405)
        assert (
            node.post(
                f"https://127.0.0.1:{wire}/api/v1/access/pair", json={}
            ).status_code
            == 404
        )
        resp = phone.post(
            "access/pair", json={"code": invite(c, "client"), "name": "phone"}
        )
        checked(resp)
        assert "Secure" in resp.headers["set-cookie"]
        assert phone.get("snapshot").is_success
        assert phone.get("access/peers").status_code == 403
