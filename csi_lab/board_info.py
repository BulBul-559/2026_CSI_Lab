"""Optional CSI4 INFO extension shared by serial, Ethernet and radio bridges."""

import re
import secrets
from contextlib import closing

from serial.tools import list_ports

from .capacity import range_issue
from .hardware.iq_mode import ModeError, ModeInfo
from .hardware.protocol import Lab
from .hardware.serial_io import open_port
from .hardware.transport import Ethernet

SERIALS = {"68B1A67CFFBCF0118841157148E9DE0F": 2, "5C94142152": 0, "5C94141790": 1}


def _csi_active(port, fid, expected):
    """Only MINFO may precede a first CSI probe on a registered dual image."""
    verify_usb({"hardware_id": expected["serial"], "port": port, "firmware_id": fid})
    with closing(open_port(port, 921600 if fid == 2 else 4000000)) as wire:
        wire.timeout = wire.write_timeout = 0.15
        request = b"\nMINFO\n" if fid == 2 else b"MINFO\n"
        if wire.write(request) != len(request):
            return False
        for _ in range(4):
            reply = wire.readline(257)
            if not reply or reply.startswith(b"@MODE "):
                break
        info = ModeInfo.parse(reply)
    return (
        info.running == "csi"
        and info.mac == expected["mac"]
        and info.running_elf == expected["csi_elf"]
        and info.state == "valid"
        and info.idle
    )


def unavailable_csi(checks):
    """Do not remove a legacy board unless explicitly enrolled for dual use."""
    devices = list_ports.comports()
    blocked = set()
    for check in checks:
        serial = check["serial"]
        fid = SERIALS.get(serial)
        if fid is None:
            continue
        ports = [p.device for p in devices if p.serial_number == serial]
        if check["state"] == "blocked":
            blocked.add(fid)
        elif not ports:
            # Wireless candidates may continue only after CSI was attested.
            if check["state"] != "csi":
                blocked.add(fid)
        else:
            try:
                if len(ports) != 1 or not _csi_active(ports[0], fid, check):
                    blocked.add(fid)
            except (OSError, ValueError, ModeError):
                blocked.add(fid)
    return blocked


def verify_usb(board):
    """A port name can be reassigned between enumeration and an idle probe."""
    identity = board.get("hardware_id")
    if SERIALS.get(identity) != board["firmware_id"] or not any(
        port.device == board["port"] and port.serial_number == identity
        for port in list_ports.comports()
    ):
        raise ValueError("USB 序列号或端口发生变化")


def parse_info(raw, fid):
    if b"@CAP " not in raw:
        return None
    text = raw.rsplit(b"@CAP ", 1)[1].decode("ascii").strip()
    fields, _, built = text.partition("|")
    (
        version,
        board,
        mac,
        fw,
        build,
        boot,
        up,
        reset,
        ram,
        slots,
        proto,
        bands,
        modes,
        paths,
        idle,
    ) = fields.split()
    if (
        version != "1"
        or idle not in ("0", "1")
        or int(board) != fid
        or not re.fullmatch("[0-9a-f]{12}", mac)
        or not all(re.fullmatch("[0-9a-f]{16}", s) for s in (boot, build))
        or min(int(up), int(reset), int(ram)) < 0
        or int(slots) < -1
        or not 0 <= int(proto) <= 0xFF
        or not re.fullmatch(r"\d+\.\d+\.\d+", fw)
        or len(built) > 60
        or not set(paths.split(",")) <= {"usb", "air", "ethernet", "cache"}
    ):
        raise ValueError("板端能力或身份应答不匹配")
    return {
        "physical_id": mac,
        "firmware": fw,
        "build_id": build,
        "built_at": built.strip() or None,
        "boot_id": boot,
        "uptime_ms": int(up),
        "reset_reason": int(reset),
        "psram_bytes": int(ram),
        "slots": int(slots) if int(slots) >= 0 else None,
        "protocols": [i + 1 for i in range(8) if int(proto) & (1 << i)],
        "bands": [name for i, name in enumerate(("2.4", "5")) if int(bands) & (1 << i)],
        "modes": [i for i in range(18) if int(modes, 16) & (1 << i)],
        "paths": paths.split(","),
        "idle": idle == "1",
    }


def query(lab, bridge, fid):
    line = "INFO" if bridge == fid else f"WHO {fid} {secrets.randbits(31) or 1}"
    reply = lab.cmd(bridge, line)
    return None if reply[1] else parse_info(lab.extra, fid)


def enrich(scan):
    """Only called by an idle Agent after the Hub accepts this extension."""
    boards = scan["devices"]
    peers = {
        p["firmware_id"]: p["via"]
        for p in scan.get("presence", [])
        if p["result"] in ("reply", "heartbeat") and p.get("via")
    }
    for b in boards:
        if b["path"] not in ("usb", "ethernet"):
            continue
        bridge = b["firmware_id"]
        try:
            with closing(Lab()) as lab:
                if b["path"] == "ethernet":
                    port = Ethernet()
                else:
                    verify_usb(b)
                    port = open_port(b["port"], 921600 if bridge == 2 else 4000000)
                    port.timeout = 0.012
                lab.ports[bridge] = port
                info = query(lab, bridge, bridge)
                if not info:
                    continue
                b["info"] = info
                for peer, via in peers.items():
                    if via != b["port"]:
                        continue
                    remote = query(lab, bridge, peer)
                    if remote:
                        for d in boards:
                            if d["firmware_id"] == peer and d["path"] in (
                                "cache",
                                "air",
                            ):
                                d["info"] = remote
        except (OSError, ValueError, IndexError, TypeError):
            # Discovery is advisory. Prepare verifies the assigned path again.
            continue


def verify_identity(board, info):
    if issue := range_issue(info):
        raise ValueError(f"板卡 {board.get('firmware_id', '?')} {issue}")
    expected = board.get("info")
    if expected and (
        not info
        or any(
            info[k] != expected[k]
            for k in ("physical_id", "boot_id", "firmware", "build_id", "protocols")
        )
    ):
        raise ValueError("板卡身份、启动或固件发生变化，请重新检测")
