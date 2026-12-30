"""CSI4 protocol and bounded frame parsing. No serial discovery at import."""

import secrets
import struct
import sys
import time
import zlib

MODES = [
    "Legacy OFDM",
    "HT20",
    "HT40",
    "VHT20",
    "HE SU",
    "HE DCM",
    "HE ER SU",
    "HE ER DCM",
    "HT20 SGI",
    "11b",
]
MODES += ["LR 250K", "LR 500K"] + [name + " SGI" for name in MODES[2:8]]
FMT = ["11b", "OFDM", "HT", "VHT", "HE SU", "HE MU", "HE ER SU", "HE TB"]
HEAD = struct.Struct("<4sIIIIHBBBBb")


def choices(ch):
    if ch in (1, 6):
        return [4, 1]
    return [
        m
        for m in range(len(MODES))
        if not ((ch == 11 and m in (3, 13)) or (ch == 157 and m in (9, 10, 11)))
    ]


def expected(mode, force):
    if mode >= 12:
        mode -= 10
    if mode in (10, 11):
        return -2, 0
    return [1, 2, 2, 3, 4, 4, 6, 6, 2, 0][mode], 106 if force else [
        106,
        114,
        234,
        114,
        490,
        490,
        490,
        490,
        114,
        0,
    ][mode]


class Lab:
    def __init__(self):
        self.ports = {}
        self.buf = {}
        self.crc = {}

    def close(self):
        for i, p in self.ports.items():
            try:
                p.close()
            except Exception as exc:  # noqa: BLE001 - finish closing all other boards
                # A removed USB handle must not prevent peer cleanup or upload.
                print(f"Board {i} close failed: {exc}", file=sys.stderr)
        self.ports.clear()

    def cmd(self, i, cmd):
        self.extra = b""
        # The Agent has already verified and opened this port. Never fall back
        # to an unrelated legacy COM port when a device is unplugged.
        if i not in self.ports:
            raise ValueError(f"板卡 {i} 未连接")
        p = self.ports[i]
        if hasattr(p, "exchange"):
            buf = p.exchange(cmd)
            vals = list(map(int, buf.split(b"@LAB ")[-1].splitlines()[0].split()))
            if len(vals) != 9 or vals[0] != i:
                raise ValueError("以太网设备编号不匹配")
            self.extra = buf.split(b"@LAB ")[0].strip()
            return vals
        p.reset_input_buffer()
        p.write(("\n" + cmd + "\n").encode())
        until = time.monotonic() + 1.2
        buf = b""
        while time.monotonic() < until:
            buf += p.read(p.in_waiting or 1)
            if b"@LAB " in buf and b"\n" in buf.split(b"@LAB ")[-1]:
                vals = list(map(int, buf.split(b"@LAB ")[-1].splitlines()[0].split()))
                if vals[0] != i or len(vals) != 9:
                    raise ValueError((getattr(p, "port", i), vals))
                self.extra = buf.split(b"@LAB ")[0].strip()
                return vals
        raise TimeoutError((getattr(p, "port", i), cmd, buf[-100:]))

    def config(self, src, ch, mode, force, period):
        if mode == 0:
            force = 1  # S31 legacy RX otherwise repeats a stale buffer.
        if (
            ch not in (1, 6, 11, 157)
            or mode not in choices(ch)
            or src not in range(2 if ch == 157 else 3)
            or force not in (0, 1)
            or not 500 <= period <= 100000
        ):
            raise ValueError("配置超出范围")
        self.src = src
        self.rx = [i for i in range(2 if ch == 157 else 3) if i != src]
        self.gen = secrets.randbits(31)
        self.states = {}
        for i in [src] + self.rx:
            self.buf[i] = bytearray()
            self.crc[i] = 0
            self.states[i] = self.cmd(
                i, f"CFG {src} {ch} {mode} {force} {period} {self.gen}"
            )
            # IDF 6.1 sometimes validates a 5 GHz peer against the last 2.4 GHz
            # protocol mask. Warm up AX without starting TX, then retry once.
            if i == src and ch == 157 and self.states[i][1] == 0x3066:
                self.cmd(i, f"CFG {src} 11 4 0 {period} 0")
                self.states[i] = self.cmd(
                    i, f"CFG {src} {ch} {mode} {force} {period} {self.gen}"
                )
        return self.states

    def read(self, i, with_noise=False):
        p = self.ports[i]
        b = self.buf[i]
        b.extend(p.read(p.in_waiting))
        frames = []
        while len(b) >= HEAD.size:
            if not b.startswith((b"C4IQ", b"C5IQ")):
                k = min(
                    (j for j in (b.find(b"C4IQ"), b.find(b"C5IQ")) if j >= 0),
                    default=-1,
                )
                del b[: k if k >= 0 else -3]
                continue
            _, gen, seq, ts, drop, n, fmt, ch, second, bad, rssi = HEAD.unpack_from(b)
            if not 0 < n <= 508:
                del b[:4]
                continue
            start = HEAD.size + int(b.startswith(b"C5IQ"))
            end = start + n
            if len(b) < end + 4:
                break
            if zlib.crc32(b[:end]) != int.from_bytes(b[end : end + 4], "little"):
                self.crc[i] += 1
                del b[:4]
                continue
            if gen == self.gen:
                row = (
                    seq,
                    ts,
                    fmt,
                    n,
                    ch,
                    second,
                    rssi,
                    bad,
                    bytes(b[start:end]),
                    drop,
                )
                if with_noise:
                    noise = (
                        struct.unpack_from("b", b, HEAD.size)[0]
                        if start > HEAD.size
                        else None
                    )
                    row += (noise,)
                frames.append(row)
            del b[: end + 4]
        return frames
