"""CSI4 adapter. All port operations run on one thread, no autonomous re-arming."""

import time
from contextlib import ExitStack, suppress

from serial.tools import list_ports

from .board_info import SERIALS, query, verify_identity, verify_usb
from .capacity import CACHE_TARGET, cache_duration_ms
from .hardware.protocol import Lab
from .hardware.serial_io import open_port
from .hardware.transport import ETH, Burst, Ethernet, wire_row
from .readout import Reader, transfer_stats


def discover(
    ids, ethernet=False, cache=(), air=None, *, allow_missing=False, auto_paths=False
):
    actual = {
        SERIALS[p.serial_number]: p
        for p in list_ports.comports()
        if p.serial_number in SERIALS
    }
    result = []
    for fid in ids:
        opt = {}
        if fid == air:
            path, port, identity = "air", f"air-{fid}", f"wireless-{fid}"
        elif (fid in cache and not auto_paths) or (
            auto_paths and fid < 2 and fid not in actual
        ):
            path, port, identity = "cache", f"cache-{fid}", f"wireless-{fid}"
            opt["cache_capacity"] = CACHE_TARGET
            if auto_paths:
                opt["cache_fallback"] = True
        elif fid == 2 and ethernet:
            path, port, identity = "ethernet", ETH, "ethernet-2"
        else:
            if fid not in actual:
                if allow_missing:
                    continue
                raise ValueError(f"找不到板卡 {fid}")
            p = actual[fid]
            path, port, identity = "usb", p.device, p.serial_number
        result.append(
            dict(firmware_id=fid, port=port, path=path, hardware_id=identity, **opt)
        )
    return result


def ethernet_status():
    """Verify the dedicated S31 link with INFO only. USB presence says nothing about it."""
    try:
        port = Ethernet()
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            return "unsupported"
        return "no_interface"
    except (TypeError, ValueError):
        return "unsupported"
    try:
        lab = Lab()
        lab.ports[2] = port
        status = lab.cmd(2, "INFO")
        return "up" if status[1] == 0 else "no_reply"
    except (OSError, ValueError, IndexError):
        return "no_reply"
    finally:
        port.close()


def scan_links(args):
    """Scan only the configured devices. Do not issue radio commands while idle."""
    eth = ethernet_status() if 2 in args.ids and args.air != 2 else None
    links = discover(
        args.ids,
        False,
        args.cache,
        args.air,
        allow_missing=True,
        auto_paths=args.auto_paths,
    )
    if eth == "up":
        ethernet = {
            "firmware_id": 2,
            "port": ETH,
            "path": "ethernet",
            "hardware_id": "ethernet-2",
        }
        links.insert(0 if args.ethernet else len(links), ethernet)
    # An empty host has no bridge for an automatic wireless candidate. Keep
    # the Agent online with an empty inventory until a registered board arrives.
    if args.auto_paths and not any(d["path"] in ("usb", "ethernet") for d in links):
        links = [d for d in links if not d.get("cache_fallback")]
    # A wireless C5 can be either a delayed receiver or the transmitter
    # controlled by a wired C5. A missing serial port does not prove power.
    if args.auto_paths and any(
        d["firmware_id"] < 2 and d["path"] == "usb" for d in links
    ):
        wired = {d["firmware_id"] for d in links if d["path"] in ("usb", "ethernet")}
        for fid in args.ids:
            if fid in wired or fid == args.air:
                continue
            links.append(
                {
                    "firmware_id": fid,
                    "port": f"air-{fid}",
                    "path": "air",
                    "hardware_id": f"air-{fid}",
                    "air_fallback": True,
                }
            )
    return {"devices": links, "ethernet": eth}


class PartialReadError(OSError):
    """Complete rows consumed before another USB lane failed."""

    def __init__(self, rows, error):
        super().__init__(str(error))
        self.rows = rows


class Driver:
    def __init__(self, inventory):
        self.set_inventory(inventory)
        self.window = 16
        self.pressure = lambda: False
        self.lab = None
        self.burst = None
        self.sending = False
        self.rx = {}
        self.bridge = None
        self.tx = None
        self.tele = {}
        self.limit = None

    def set_inventory(self, boards):
        self.inventory = {(d["firmware_id"], d["path"]): d for d in boards}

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

    def open_idle(self, mine):
        # A failed probe must only close handles. Driver.close() also sends
        # STOP / HOME, so publish the Lab to the driver only after all checks.
        lab = Lab()
        lab.gen = self.c["gen"]

        def check(board, bridge):
            fid = board["firmware_id"]
            info = query(lab, bridge, fid)
            verify_identity(board, info)
            if not info["idle"]:
                raise ValueError(f"板卡 {fid} 仍有操作，请等待空闲后重新检查")

        with ExitStack() as cleanup:
            cleanup.callback(lab.close)
            for d in mine.values():
                i = d["firmware_id"]
                if d["path"] in ("air", "cache"):
                    continue
                if d["path"] == "ethernet":
                    port = Ethernet()
                else:
                    verify_usb(d)
                    port = open_port(d["port"], 921600 if i == 2 else 4000000)
                    port.timeout = 0.01
                lab.ports[i] = port
                lab.buf[i] = bytearray()
                lab.crc[i] = 0
                check(d, i)
            for d in mine.values():
                if d["path"] in ("cache", "air"):
                    check(d, self.tx if d["path"] == "cache" else self.bridge)
            cleanup.pop_all()
        return lab

    def configure(self, p, observation=False):
        self.close()
        self.tele = {}
        self.limit = None
        cfg = p["config"]
        dev = p["devices"]
        mine = {r: dev[r] for r in p["assigned_roles"]}
        for r, d in mine.items():
            local = self.inventory.get((d["firmware_id"], d["path"]))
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
        self.bridge = None
        if "tx" in mine and cfg["tx_path"] == "air":
            self.bridge = next(
                (self.rx[d["role"]] for d in cfg["rx"] if d["role"] in self.rx),
                None,
            )
            if self.bridge is None:
                raise ValueError("无线发射控制需要同节点的 USB 接收板")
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
        self.lab = self.open_idle(mine)
        self.line = "CFG {src} {ch} {mode} {force} {period} {gen}".format(**self.c)
        for i in self.lab.ports:
            self.cmd(i, "HOME")
        if cache:
            time.sleep(0.45)
            self.burst = Burst(self.c, self.cmd, self.lab.ports[src])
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
                status = self.burst.inspect(i)
                target = p.get("required_slots", p.get("target_count", 1))
                if status["count"]:
                    raise ValueError(f"{r} 路无线缓存在采集前未清空")
                if status["capacity"] < target:
                    raise ValueError(
                        f"{r} 路仅有 {status['capacity']} 个缓存槽，目标 {target} 包。"
                        "请检查接收板固件与 PSRAM，或改用 USB。"
                    )
                report.update(
                    cache_capacity=status["capacity"],
                    read_protocol="RANGE",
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
            if self.bridge is not None:
                self.check_air(cfg)
                reports["tx"].update(source="air_csi", bridge=self.bridge)
                for r, i in self.rx.items():
                    if i == self.bridge:
                        reports[r].update(source="CFG", actual=self.tele[str(i)])
        return reports

    def check_air(self, cfg):
        # AIR itself is acknowledged by the wired bridge, not the transmitter.
        # Lab.read checks CRC and frame_epoch. Consume only setup previews here,
        # before any recording exists. Formal samples get a fresh frame_epoch.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            self.renew()
            for row in self.lab.read(self.bridge, True):
                if (
                    row[2] == cfg["fmt"]
                    and row[3] in (cfg["length"], cfg["length"] + 2)
                    and row[4] == cfg["channel"]
                    and row[5] == cfg["secondary"]
                    and not row[7]
                ):
                    return
            time.sleep(0.005)
        raise ValueError(
            "无线发射未收到本次会话的有效 CSI，请检查发射板供电、固件和距离"
        )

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
                + cache_duration_ms(target, self.c["period"], cap) / 1000
            )
        self.keep = 0
        self.renew()

    def trial_transmit(self, target):
        # Wired and cached tests both stop locally even if the Hub stalls.
        self.limit = (
            time.monotonic()
            + cache_duration_ms(target, self.c["period"], target + 8) / 1000
        )
        self.transmit(target)

    def release_trial(self, p):
        """Verify that every assigned board is home before relinquishing it."""
        if not self.lab:
            raise RuntimeError("未能确认板卡已停止")
        self.halt()
        if self.burst:
            self.burst.close()
            self.burst = None
        for i in self.lab.ports:
            self.cmd(i, "HOME")
        for role in p["assigned_roles"]:
            board = p["devices"][role]
            fid = board["firmware_id"]
            bridge = {"cache": self.tx, "air": self.bridge}.get(board["path"], fid)
            info = query(self.lab, bridge, fid)
            verify_identity(board, info)
            if not info or not info["idle"]:
                raise RuntimeError(f"{role} 未确认空闲，请核对设备供电")
        self.lab.close()
        self.lab = None
        self.rx = {}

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
        rows = {}
        try:
            for role, port in self.rx.items():
                rows[role] = [wire_row(f) for f in self.lab.read(port, True)]
        except (OSError, ValueError, RuntimeError) as exc:
            if not any(rows.values()):
                raise
            raise PartialReadError(rows, exc) from exc
        return rows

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
        begin = time.monotonic_ns()
        stats = self.transfer = transfer_stats(bool(self.burst))
        if self.limit and cmd["type"] in ("drain", "trial_drain"):
            while self.sending and alive():
                append(self.read())
                time.sleep(0.003)
        self.halt()
        end = time.monotonic() + 0.15
        while time.monotonic() < end and alive():
            append(self.read())
            time.sleep(0.003)
        stats["stop_ns"] = time.monotonic_ns() - begin
        summary = {}
        p = cmd["payload"]
        buffered = {}
        for r in p["assigned_items"]:
            i = p["devices"][r]["firmware_id"]
            if r in self.rx:
                summary[r] = {"crc_errors": self.lab.crc[i]}
            elif self.burst and cmd["type"] in ("drain", "trial_drain"):
                if not alive():
                    raise TimeoutError("回传中断")
                status = self.burst.inspect(i, alive)
                count = status["count"]
                if not 0 <= count <= status["capacity"]:
                    raise ValueError(f"{r} 路板端缓存数量无效")
                buffered[r] = (i, count)
                summary[r] = {"cache_count": count}
        stats["frozen_ns"] = time.monotonic_ns() - begin
        stats["expected"] = sum(n for _, n in buffered.values())
        tick = time.monotonic_ns()
        if buffered:
            capacities = {
                r: self.burst.status[str(i)]["capacity"]
                for r, (i, _) in buffered.items()
            }
            reader = Reader(
                self.lab.ports[self.tx],
                self.c["gen"],
                stats,
                alive,
                self.window,
            )
            records = reader.stream(buffered, capacities, self.pressure)
        else:
            records = ()
        for r, row in records:
            append({r: [row]})
            if p.get("trace_id") and time.monotonic_ns() >= tick:
                self.tele["transfer"] = {
                    **stats,
                    "trace_id": p["trace_id"],
                    "lanes": {k: dict(v) for k, v in stats["lanes"].items()},
                    "elapsed_ns": time.monotonic_ns() - begin,
                }
                tick = time.monotonic_ns() + 500_000_000
        stats["readout_ns"] = time.monotonic_ns() - begin
        if (
            buffered
            and p.get("trace_id")
            and p["devices"]["tx"].get("info")
            and alive()
        ):
            # A failed optional diagnostic does not invalidate captured frames.
            try:
                epoch = p["frame_epoch"]
                _, reply = self.cmd(self.tx, f"PSTAT {epoch}")
                tag, gen, *values = reply.split()
                if tag == b"@PSTAT" and int(gen) == epoch and len(values) == 6:
                    fields = (
                        "indices",
                        "sends",
                        "timeouts",
                        "observed_peak",
                        "wait_us",
                        "encode_us",
                    )
                    stats["bridge"] = dict(zip(fields, map(int, values), strict=True))
            except (OSError, ValueError):
                stats["bridge"] = None
        if buffered and p.get("trace_id"):
            self.tele["transfer"] = {
                **stats,
                "trace_id": p["trace_id"],
                "elapsed_ns": stats["readout_ns"],
            }
        return summary

    def close(self):
        self.tele.pop("transfer", None)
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
