"""LAN discovery is a routing hint only. TLS still authenticates the original Hub."""

import hashlib
import http.client
import ipaddress
import json
import secrets
import socket
import ssl
import time
from contextlib import suppress
from pathlib import Path

BROADCAST = "255.255.255.255"
MAGIC = b"CSI-LAB/1 "


def fingerprint(cert):
    return hashlib.sha256(
        ssl.PEM_cert_to_DER_cert(Path(cert).read_text("ascii"))
    ).digest()


def discover(port, pin):
    nonce = secrets.token_bytes(16)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        udp.sendto(MAGIC + nonce + pin, (BROADCAST, port))
        until = time.monotonic() + 1.5
        while time.monotonic() < until:
            udp.settimeout(max(0.01, until - time.monotonic()))
            try:
                data, (host, source) = udp.recvfrom(128)
            except TimeoutError:
                break
            if source == port and data == MAGIC + nonce:
                return host
    return None


class RoutedHTTPS(http.client.HTTPSConnection):
    """Keep the enrolled TLS name even if the IP for TCP changes."""

    def __init__(self, host, port, context, route, pin):
        super().__init__(host, port, timeout=1.8, context=context)
        self.route, self.pin = route, pin

    def connect(self):
        with socket.create_connection((self.route, self.port), self.timeout) as raw:
            secure = self._context.wrap_socket(raw, server_hostname=self.host)
            if hashlib.sha256(secure.getpeercert(True)).digest() != self.pin:
                secure.close()
                raise ssl.SSLError("Hub certificate changed")
            self.sock = secure


class Routes:
    def __init__(self, folder, ca, host, port, local=False):
        self.pin = fingerprint(ca)
        self.port = port
        self.host = host
        self.local = local
        self.settings = folder / ("hub-current.json" if local else "hub-address.json")
        self.cache = folder / ("hub-last-" + self.pin.hex()[:16] + ".txt")
        self.route = None
        self.dns = self.cache.with_suffix(".dns")

    def remember(self, hostname):
        if not self.local and hostname.endswith(".local"):
            with suppress(OSError):
                self.dns.write_text(hostname, "utf-8")

    def candidates(self):
        if self.settings.exists():
            try:
                address = json.loads(self.settings.read_text("utf-8-sig"))["address"]
                if address:
                    yield str(ipaddress.IPv4Address(address))
                    return
            except (OSError, ValueError, KeyError, TypeError):
                return
        if self.local:
            return
        with suppress(OSError, ValueError):
            yield str(ipaddress.IPv4Address(self.cache.read_text("ascii").strip()))
        yield self.host
        with suppress(OSError):
            yield discover(self.port, self.pin)
        with suppress(OSError, ValueError):
            name = self.dns.read_text("utf-8")
            if name.endswith(".local"):
                yield socket.gethostbyname(name)

    def select(self, ctx):
        tried = set()
        for ip in self.candidates():
            if not ip or ip in tried:
                continue
            tried.add(ip)
            conn = RoutedHTTPS(self.host, self.port, ctx, ip, self.pin)
            try:
                conn.connect()
            except OSError:
                continue
            finally:
                conn.close()
            self.route = ip
            if not self.local:
                with suppress(OSError, ValueError):
                    self.cache.write_text(str(ipaddress.IPv4Address(ip)), "ascii")
            return
        raise OSError("No verified Hub available")
