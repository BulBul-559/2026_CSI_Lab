"""Idle-only discovery. Never configure the radio, arm a cache or start a burst."""

import secrets
from contextlib import closing

from .board_info import verify_usb
from .hardware.protocol import Lab
from .hardware.serial_io import open_port
from .hardware.transport import Ethernet


def _read(lab, bridge, peer, nonce):
    result = lab.cmd(bridge, f"PRES {peer} {nonce}")
    if result[1]:
        return {"result": "busy" if result[1] == 0x103 else "unsupported"}
    tag, device, echoed, age = lab.extra.split()
    if tag != b"@PRES" or int(device) != peer or int(echoed) not in (0, nonce):
        raise ValueError("无线心跳应答不匹配")
    if nonce and int(echoed) == nonce:
        return {"result": "reply"}
    # An earlier announcement is not proof of a reply to a manual refresh.
    if not nonce and 0 <= int(age) <= 3000:
        return {"result": "heartbeat", "age_ms": int(age)}
    return {"result": "timeout"}


def poll(links, force=False):
    """Query each peer once across cache/air roles. Prefer the dedicated cable."""
    targets = sorted({b["firmware_id"] for b in links if b["path"] in ("air", "cache")})
    bridges = sorted(
        (b for b in links if b["path"] in ("usb", "ethernet")),
        key=lambda b: (b["path"] != "ethernet", -b["firmware_id"]),
    )
    reports = []
    for peer in targets:
        report = {"result": "no_bridge"}
        queried = set()
        for b in bridges:
            bridge = b["firmware_id"]
            if bridge == peer or bridge in queried:
                continue
            try:
                with closing(Lab()) as lab:
                    if b["path"] == "usb":
                        verify_usb(b)
                    port = (
                        Ethernet()
                        if b["path"] == "ethernet"
                        else open_port(b["port"], 921600 if bridge == 2 else 4000000)
                    )
                    lab.ports[bridge] = port
                    if b["path"] == "usb":
                        port.timeout = 0.012
                    result = None if force else _read(lab, bridge, peer, 0)
                    if not result or result["result"] == "timeout":
                        result = _read(lab, bridge, peer, secrets.randbits(31) or 1)
                    queried.add(bridge)
                    candidate = {**result, "via": b["port"]}
            except (OSError, ValueError, IndexError, TypeError):
                candidate = {"result": "bridge_error", "via": b["port"]}
            if candidate["result"] in ("reply", "heartbeat"):
                report = candidate
                break
            if report["result"] != "timeout":
                report = candidate
        reports.append({"firmware_id": peer, **report})
    return reports
