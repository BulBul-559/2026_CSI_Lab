import datetime as dt
import ipaddress
import socket
import ssl
import time
import urllib.request

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_hub import client, headers

from csi_lab import discovery, lan
from csi_lab.app import create_app


def certs(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "hub")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
            ),
            False,
        )
        .sign(key, hashes.SHA256())
    )
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (folder / "hub.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_selection():
    a = {"name": "WLAN", "address": "10.1.2.3"}
    b = {"name": "LAN", "address": "192.168.3.1"}
    assert lan.choose([a, b], "", a["address"]) == a
    assert lan.choose([a, b], "", "") is None
    assert lan.choose([a], "LAN", "") is None
    assert lan.choose([a, {"name": "SSTAP 1", "address": "10.0.0.1"}], "", "") == a


def test_dynamic(tmp_path, monkeypatch):
    certs(tmp_path)
    ca = tmp_path / "hub.pem"
    app = create_app(tmp_path / "data")
    rows = [{"name": "A", "address": "127.0.0.1", "mask": "255.0.0.0"}]
    monkeypatch.setattr(lan, "interfaces", lambda: rows)
    node, web = port(), port()
    lan.attach_dynamic(
        app,
        address="127.0.0.1",
        cert=ca,
        key=tmp_path / "key.pem",
        node_port=node,
        web_port=web,
    )
    ctx = ssl.create_default_context(cafile=str(ca))
    app.state.network.select("A")
    with client(app) as c:
        info = c.get("inventory").json()["network"]
        assert info["active"] == rows[0] and info["qr"].startswith("data:image/png")
        assert (
            c.post("network", json={"adapter": "Z"}, headers=headers("no")).status_code
            == 422
        )
        assert (
            c.post("network", json={"adapter": "A"}, headers=headers()).status_code
            == 200
        )
        monkeypatch.setattr(discovery, "BROADCAST", "127.0.0.1")
        assert discovery.discover(node, discovery.fingerprint(ca)) == "127.0.0.1"
        routes = discovery.Routes(tmp_path, ca, "127.0.0.1", node, True)
        routes.select(ctx)
        assert routes.route == "127.0.0.1"
        rows[0] = {**rows[0], "address": "127.0.0.2"}
        for _ in range(80):
            if app.state.network.info["active"] == rows[0]:
                break
            time.sleep(0.1)
        routes.select(ctx)
        assert routes.route == "127.0.0.2"
        webctx = ssl.create_default_context(cafile=str(tmp_path / "hub-web.pem"))
        with urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=webctx)
        ).open(f"https://127.0.0.2:{web}/api/v1/health", timeout=6) as res:
            assert res.status == 200
        remote = discovery.Routes(tmp_path, ca, "127.0.0.1", node)
        monkeypatch.setattr(discovery, "discover", lambda p, k: "127.0.0.2")
        remote.select(ctx)
        assert remote.route == routes.route
        assert next(remote.candidates()) == routes.route
        remote.settings.write_text('{"address":"127.0.0.2"}')
        remote.remember("pc-a.local")
        assert remote.dns.read_text() == "pc-a.local"
        remote.pin = bytes(32)
        with pytest.raises(OSError):
            remote.select(ctx)
