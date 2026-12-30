"""Single-interface LAN listeners. Loopback management stays up during DHCP changes."""

import datetime as dt
import ipaddress
import json
import logging
import socket
import threading
import time
from contextlib import ExitStack, asynccontextmanager, suppress

import psutil
import segno
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from .discovery import MAGIC, fingerprint
from .listeners import listener
from .nodes import node_app

log = logging.getLogger("uvicorn.error")


def interfaces():
    stats = psutil.net_if_stats()
    rows = []
    for name, entries in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for entry in entries:
            if entry.family != socket.AF_INET or not entry.netmask:
                continue
            ip = ipaddress.IPv4Address(entry.address)
            if (
                ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_unspecified
            ):
                continue
            rows.append({"name": name, "address": str(ip), "mask": entry.netmask})
    return rows


def choose(rows, manual, previous):
    if manual:
        return next((r for r in rows if r["name"] == manual), None)
    safe = [
        r
        for r in rows
        if not any(
            s in r["name"].lower()
            for s in (
                "vpn",
                "virtual",
                "tailscale",
                "sstap",
                "vethernet",
                "vmware",
                "docker",
                "tunnel",
                "wsl",
                "zerotier",
                "bluetooth",
                "蓝牙",
            )
        )
        and any(
            ipaddress.IPv4Address(r["address"]) in ipaddress.ip_network(net)
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
    ]
    for r in safe:
        if r["address"] == previous:
            return r
    return safe[0] if len(safe) == 1 else None


def web_certificate(cert, key, address, name):
    # Keep the enrolled certificate untouched. Only the web leaf follows DHCP.
    original = x509.load_pem_x509_certificate(cert.read_bytes())
    path = cert.with_name("hub-web.pem")
    now = dt.datetime.now(dt.UTC)
    names = x509.SubjectAlternativeName(
        [x509.DNSName(name), x509.IPAddress(ipaddress.IPv4Address(address))]
    )
    if path.exists():
        with suppress(ValueError, x509.ExtensionNotFound):
            old = x509.load_pem_x509_certificate(path.read_bytes())
            if (
                old.extensions.get_extension_for_class(
                    x509.SubjectAlternativeName
                ).value
                == names
                and old.public_key() == original.public_key()
                and old.not_valid_after_utc > now + dt.timedelta(days=1)
            ):
                return path
    private = serialization.load_pem_private_key(key.read_bytes(), password=None)
    if private.public_key() != original.public_key():
        raise ValueError("Hub key mismatch")
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    leaf = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=90))
        .add_extension(names, False)
        .sign(private, hashes.SHA256())
    )
    path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    return path


def save(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj), encoding="utf-8")
    temp.replace(path)


class Network:
    def __init__(self, app, address, cert, key, node_port, web_port):
        self.app, self.cert, self.key = app, cert, key
        self.node_port, self.web_port = node_port, web_port
        self.config = cert.with_name("hub-network.json")
        self.current = cert.with_name("hub-current.json")
        self.manual = (
            json.loads(self.config.read_text())["adapter"]
            if self.config.exists()
            else ""
        )
        self.previous = address
        self.name = socket.gethostname().split(".")[0].lower() + ".local"
        app.state.store.lan_hostname = self.name
        self.stop = threading.Event()
        self.info = {}
        self.pin = fingerprint(cert)
        self.hosts = set()
        self.ready = threading.Event()

    def select(self, adapter):
        save(self.config, {"adapter": adapter})
        self.manual = adapter

    def serve(self):
        active = None
        stack = ExitStack()
        udp = None
        try:
            while not self.stop.is_set():
                try:
                    rows = interfaces()
                    pick = choose(rows, self.manual, self.previous)
                    if active != pick:
                        stack.close()
                        self.hosts.clear()
                        active = udp = None
                        if pick:
                            ip = pick["address"]
                            web = web_certificate(self.cert, self.key, ip, self.name)
                            stack.enter_context(
                                listener(
                                    node_app(self.app.state.store),
                                    ip,
                                    self.node_port,
                                    self.cert,
                                    self.key,
                                )
                            )
                            stack.enter_context(
                                listener(self.app, ip, self.web_port, web, self.key)
                            )
                            self.hosts.update((ip, self.name))
                            url = f"https://{ip}:{self.web_port}/"
                            qr = segno.make_qr(url).png_data_uri(scale=5)
                            save(self.current, {"address": ip})
                            self.previous = ip
                            active = pick
                            try:
                                udp = stack.enter_context(
                                    socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                                )
                                udp.bind(("", self.node_port))
                                udp.settimeout(0.25)
                            except OSError:
                                udp = None
                    self.info = {
                        "adapters": rows,
                        "adapter": self.manual,
                        "active": active,
                        "discovery": bool(udp),
                        "url": url if active else None,
                        "qr": qr if active else None,
                        "hostname": self.name,
                        "node_port": self.node_port,
                        "issue": None
                        if active
                        else "没有唯一可用的局域网地址，请在 PC-A 选择网卡",
                    }
                    self.ready.set()
                    if not udp:
                        self.stop.wait(2)
                        continue
                    net = ipaddress.IPv4Network((ip, active["mask"]), strict=False)
                    until = time.monotonic() + 2
                    while time.monotonic() < until and not self.stop.is_set():
                        with suppress(OSError):
                            msg, addr = udp.recvfrom(128)
                            if (
                                len(msg) == len(MAGIC) + 48
                                and msg.startswith(MAGIC)
                                and msg.endswith(self.pin)
                                and ipaddress.IPv4Address(addr[0]) in net
                            ):
                                udp.sendto(msg[:-32], addr)
                except Exception:
                    log.exception("LAN listener unavailable")
                    stack.close()
                    self.hosts.clear()
                    active = udp = None
                    self.info = {
                        "adapters": [],
                        "adapter": self.manual,
                        "issue": "局域网启动失败，请检查证书、网卡和端口",
                    }
                    self.ready.set()
                    self.stop.wait(4)
        finally:
            stack.close()


def attach_dynamic(app, **kwargs):
    net = app.state.network = Network(app, **kwargs)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def context(main):
        async with original(main):
            thread = threading.Thread(target=net.serve, name="hub-network")
            thread.start()
            try:
                net.ready.wait(8)
                yield
            finally:
                net.stop.set()
                thread.join()

    app.router.lifespan_context = context
