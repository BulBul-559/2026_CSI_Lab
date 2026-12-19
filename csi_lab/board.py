"""CSI4 adapter. All port operations run on one thread, no autonomous re-arming."""

import time
from contextlib import suppress

from serial.tools import list_ports

from modes import Lab
from radio import open_port
from transport import ETH, Burst, Ethernet, wire_row

SERIALS = {"68B1A67CFFBCF0118841157148E9DE0F": 2, "5C94142152": 0, "5C94141790": 1}


def discover(ids, ethernet=False, cache=(), air=None):
    actual = {
        SERIALS[p.serial_number]: p
        for p in list_ports.comports()
        if p.serial_number in SERIALS
    }
    result = []
    for fid in ids:
        opt = {}
        if fid in cache:
            path, port, identity = "cache", f"cache-{fid}", f"wireless-{fid}"
            opt["cache_capacity"] = 128
        elif fid == air:
            path, port, identity = "air", f"air-{fid}", f"wireless-{fid}"
        elif fid == 2 and ethernet:
            path, port, identity = "ethernet", ETH, "ethernet-2"
        else:
            if fid not in actual:
                raise ValueError(f"找不到板卡 {fid}")
            p = actual[fid]
            path, port, identity = "usb", p.device, p.serial_number
        result.append(
            dict(firmware_id=fid, port=port, path=path, hardware_id=identity, **opt)
        )
    return result


class Driver:
    def __init__(self, inventory):
        self.inventory = {d["firmware_id"]: d for d in inventory}
        self.lab = None
        self.burst = None
        self.sending = False
        self.rx = {}
        self.bridge = None
        self.tx = None
        self.tele = {}
        self.limit = None

    def cmd(self, i, line):
        st = self.lab.cmd(i, line)
        if st[1]:
            raise ValueError(f"{i} {line.split()[0]} rc={st[1]}")
        self.tele[str(i)] = {
            "temperature_c": st[7] / 1000,
            "channel": st[2],
            "frame_epoch": st[8],
            "drops": st[6],
        }
        return st, self.lab.extra

    def cfg(self, i):
        try:
            st, _ = self.cmd(i, self.line)
        except ValueError:
            if i != self.tx or self.c["ch"] != 157:
                raise
            self.cmd(i, f"CFG {i} 11 4 0 10000 0")
            st, _ = self.cmd(i, self.line)
        if st[8] != self.lab.gen or st[2] != self.c["ch"]:
            raise ValueError("配置应答不匹配")
        return st

    def configure(self, p, observation=False):
        self.close()
        self.tele = {}
        self.limit = None
        cfg = p["config"]
        dev = p["devices"]
        mine = {r: dev[r] for r in p["assigned_roles"]}
        for r, d in mine.items():
            local = self.inventory.get(d["firmware_id"])
            if not local or any(
                d[k] != local[k] for k in ("hardware_id", "port", "path")
            ):
                raise ValueError(f"{r} 设备身份发生变化")
        src = dev["tx"]["firmware_id"]
        self.rx = {
            r: d["firmware_id"]
            for r, d in mine.items()
            if r != "tx" and d["path"] == "usb"
        }
        self.tx = src if "tx" in mine and cfg["tx_path"] != "air" else None
        self.bridge = (
            self.rx[cfg["rx"][0]["role"]]
            if "tx" in mine and cfg["tx_path"] == "air"
            else None
        )
        cache = [d["firmware_id"] for d in mine.values() if d["path"] == "cache"]
        self.c = {
            "src": src,
            "ch": cfg["channel"],
            "mode": cfg["mode_id"],
            "force": int(cfg["ltf"] == "force_lltf"),
            "period": cfg["period_us"],
            "gen": p["frame_epoch"],
            "cache": cache,
        }
        self.lab = Lab()
        self.lab.gen = self.c["gen"]
        self.line = "CFG {src} {ch} {mode} {force} {period} {gen}".format(**self.c)
        for d in mine.values():
            i = d["firmware_id"]
            if d["path"] in ("air", "cache"):
                continue
            if d["path"] == "ethernet":
                port = Ethernet()
            else:
                if not any(
                    port.device == d["port"] and port.serial_number == d["hardware_id"]
                    for port in list_ports.comports()
                ):
                    raise ValueError("USB 序列号或端口发生变化")
                port = open_port(d["port"], 921600 if i == 2 else 4000000)
                port.timeout = 0.01
            self.lab.ports[i] = port
            self.lab.buf[i] = bytearray()
            self.lab.crc[i] = 0
            self.cmd(i, "INFO")
            self.cmd(i, "HOME")
        if cache:
            time.sleep(0.45)
            self.burst = Burst(self.c, self.cmd)
            self.burst.arm()
        for i in self.lab.ports:
            if i != self.bridge:
                self.cfg(i)
        reports = {}
        for r, d in mine.items():
            i = d["firmware_id"]
            report = {k: d[k] for k in ("hardware_id", "firmware_id")}
            report.update(
                channel=cfg["channel"], mode_id=cfg["mode_id"], mode_source="requested"
            )
            if i in cache:
                self.burst.pull(i, 65535)
                self.burst.pull(i, 65534)
                status = self.burst.status[str(i)]
                if status["count"] or status["capacity"] < p.get("target_count", 1):
                    raise ValueError("缓存容量不足或未清空")
                report.update(
                    cache_capacity=status["capacity"],
                    count=status["count"],
                    source="RAM",
                )
            elif i == self.bridge or d["path"] == "air":
                report.update(source="bridge_pending")
            else:
                report.update(source="CFG", actual=self.tele[str(i)])
            reports[r] = report
        if observation and not any(d["path"] == "cache" for d in dev.values()):
            self.transmit(None)
        return reports

    def transmit(self, target):
        if self.bridge is not None:
            self.cmd(
                self.bridge, "AIR {src} {ch} {mode} {period} {gen}".format(**self.c)
            )
            self.cfg(self.bridge)
        elif self.tx is None:
            return
        self.sending = True
        if self.burst:
            cap = min(v["capacity"] for v in self.burst.status.values())
            self.limit = (
                time.monotonic()
                + min(target + max(8, target // 5), cap) * self.c["period"] / 1e6
                + 0.04
            )
        self.keep = 0
        self.renew()

    def renew(self):
        if not self.sending:
            return
        t = time.monotonic()
        if self.limit and t >= self.limit:
            self.halt()
            return
        if t < self.keep:
            return
        if self.bridge is not None:
            self.lab.ports[self.bridge].write(b"KEEP\n")
        else:
            ms = max(1, min(2400, int((self.limit - t) * 1000))) if self.limit else 2400
            st, _ = self.cmd(self.tx, f"RUN {ms}")
            if st[8] != self.lab.gen:
                raise ValueError("发射端已复位")
        self.keep = t + 0.72

    def read(self):
        if not self.lab:
            return {}
        self.renew()
        return {
            r: [wire_row(f) for f in self.lab.read(i, True)] for r, i in self.rx.items()
        }

    def halt(self):
        if not self.lab:
            return
        self.sending = False
        if self.bridge is not None and self.bridge in self.lab.ports:
            for _ in range(3):
                self.lab.ports[self.bridge].write(b"HALT\n")
                time.sleep(0.035)
        elif self.tx in self.lab.ports:
            self.cmd(self.tx, "STOP")

    def drain(self, cmd, append, alive):
        if self.limit and cmd["type"] == "drain":
            while self.sending and alive():
                append(self.read())
                time.sleep(0.003)
        self.halt()
        end = time.monotonic() + 0.15
        while time.monotonic() < end and alive():
            append(self.read())
            time.sleep(0.003)
        summary = {}
        p = cmd["payload"]
        for r in p["assigned_items"]:
            i = p["devices"][r]["firmware_id"]
            if r in self.rx:
                summary[r] = {"crc_errors": self.lab.crc[i]}
            elif self.burst:
                self.burst.pull(i, 65535)
                count = self.burst.status[str(i)]["count"]
                for index in range(count):
                    if not alive():
                        raise TimeoutError("回传中断")
                    append({r: [self.burst.pull(i, index)]})
                summary[r] = {"cache_count": count}
        return summary

    def close(self):
        if self.lab:
            with suppress(Exception):
                self.halt()
            if self.burst:
                with suppress(Exception):
                    self.burst.close()
            for i in self.lab.ports:
                with suppress(Exception):
                    self.cmd(i, "HOME")
            self.lab.close()
        self.lab = self.burst = None
        self.rx = {}
