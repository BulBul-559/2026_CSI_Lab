"""Serial protocol, paired probe verification and bounded S31 transmission."""
from collections import deque, namedtuple
from contextlib import contextmanager, ExitStack
import argparse
import json
from pathlib import Path
import struct
import threading
import time
import zlib

import serial

Frame = namedtuple("Frame", "seq tx_us rx_us drops rssi invalid tones")
WIRE = struct.Struct("<4xIIIIbB106sI")
MAGIC = b"DCS1"
STATUS = b"DUALRX "


def open_port(name, speed):
    port = serial.Serial(baudrate=speed, timeout=.045, write_timeout=1)
    port.dtr = port.rts = False
    port.port = name
    port.open()
    port.reset_input_buffer()
    return port


def command(port, line):
    port.write(("\n" + line + "\n").encode())
    end = time.monotonic() + 2
    while time.monotonic() < end:
        reply = port.readline().strip()
        if reply.startswith(b"S31TX "):
            return {k: int(v) for k, v in (w.split("=") for w in reply.decode().split()[1:])}
        if reply.startswith(b"ERR "):
            raise RuntimeError(reply.decode(errors="replace"))
    raise RuntimeError(f"{port.port} 未响应 {line}")


class Receiver:
    def __init__(self, number, name, capacity=6500):
        self.number, self.name = number, name
        self.rows = deque(maxlen=capacity)
        self.buffer = bytearray()
        self.bad = self.count = 0
        self.status = self.error = ""
        self.stopped = threading.Event()
        self.last = 0
        self.reference = None
        self.record_file = None
        self.status_file = None

    def feed(self, data):
        b = self.buffer
        b.extend(data)
        while len(b) >= len(STATUS):
            if b.startswith(STATUS):
                end = b.find(b"\n")
                if end < 0 and len(b) < 150:
                    return
                if 0 < end < 150:
                    self.status = b[:end].decode("ascii", errors="replace")
                    if self.status_file is not None:
                        print(self.status, file=self.status_file, flush=True)
                    del b[:end+1]
                    continue
            if not b.startswith(MAGIC):
                locations = (b.find(MAGIC, 1), b.find(STATUS, 1))
                del b[:min((i for i in locations if i >= 0), default=len(b)-6)]
                continue
            if len(b) < WIRE.size:
                return
            fields = WIRE.unpack_from(b)
            if zlib.crc32(b[:WIRE.size-4]) != fields[-1]:
                self.bad += 1
                del b[:1]
                continue
            if self.record_file is not None:
                self.record_file.write(b[:WIRE.size])
            del b[:WIRE.size]
            frame = Frame(*fields[:-1])
            if self.reference is None:
                self.reference = frame
            self.rows.append(frame)
            self.count += 1
            self.last = time.monotonic()

    def read(self, port):
        try:
            while not self.stopped.is_set():
                self.feed(port.read(port.in_waiting or 1320))
        except Exception as exc:
            self.error = str(exc)

    @contextmanager
    def listen(self):
        with open_port(self.name, 115200 if self.number == 1 else 4000000) as port:
            worker = threading.Thread(target=self.read, args=(port,), daemon=True)
            worker.start()
            try:
                yield self
            finally:
                self.stopped.set()
                worker.join(timeout=1)


@contextmanager
def connect(args, capacity=6500):
    with ExitStack() as stack:
        tx = stack.enter_context(open_port(args.tx, 115200))
        command(tx, "TX STOP")
        time.sleep(.08)
        initial = command(tx, f"TX SET {args.period} 48 {args.rate}")
        if (initial["channel"], initial["period_us"], initial["rate_mbps"]) != (11, args.period, args.rate):
            raise RuntimeError(str(initial))
        receivers = [stack.enter_context(Receiver(i, name, capacity).listen())
                     for i, name in enumerate((args.rx1, args.rx2), 1)]
        end = time.monotonic() + 3
        while not all(r.status for r in receivers) and time.monotonic() < end:
            time.sleep(.04)
        for r in receivers:
            if not r.status.startswith(f"DUALRX id={r.number} ch=11 "):
                raise RuntimeError(f"{r.name} 未识别 RX{r.number} · {r.status or r.error}")
        try:
            yield tx, receivers, initial
        finally:
            command(tx, "TX STOP")


def key(frame):
    return frame.seq, frame.tx_us


def probe(args):
    with connect(args, (args.seconds+2)*1000000//args.period) as (tx, receivers, initial):
        print([r.status for r in receivers], flush=True)
        command(tx, f"TX START {args.seconds}")
        time.sleep(args.seconds+.15)
        end = command(tx, "TX STOP")
        time.sleep(1.1)
    sent = end["accepted"] - initial["accepted"]
    keys = [set(map(key, r.rows)) for r in receivers]
    common = keys[0] & keys[1]
    report = dict(seconds=args.seconds, sent=sent, paired=len(common),
                  paired_hz=len(common)/args.seconds, paired_pct=100*len(common)/max(sent, 1),
                  before=initial, after=end, receivers=[])
    for r, unique in zip(receivers, keys):
        first, last = (r.rows[0], r.rows[-1]) if r.rows else (None, None)
        report["receivers"].append(dict(port=r.name, received=r.count, unique=len(unique),
            rate=r.count/args.seconds, crc_errors=r.bad, status=r.status, error=r.error,
            first=key(first) if first else None, last=key(last) if last else None,
            rssi=last.rssi if last else None, drops=last.drops-first.drops if last else None))
    print(json.dumps(report, indent=2))
    if args.report:
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if common else 1


def options():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tx", default="COM8")
    parser.add_argument("--rx1", default="COM6")
    parser.add_argument("--rx2", default="COM9")
    parser.add_argument("--rate", type=int, default=24, choices=(6, 24, 54))
    parser.add_argument("--period", type=int, default=500, choices=range(500, 100001), metavar="US")
    return parser


if __name__ == "__main__":
    parser = options()
    parser.add_argument("--seconds", type=int, choices=range(1, 121), default=5, metavar="SEC")
    parser.add_argument("--report", type=Path)
    raise SystemExit(probe(parser.parse_args()))
