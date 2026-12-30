"""Isolated CH11, one ESP transmitter, C5 or mixed receivers, no repeat.

Default only checks local manifests. --preflight reads MINFO and shows a
fingerprint of the schedule, observed boot IDs and image pairs. --execute
requires that fingerprint again and a fresh output directory. No Hub writes.
"""

import argparse
import hashlib
import json
import os
from contextlib import ExitStack, closing
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from uuid import uuid4

from csi_lab.hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    SHORT_PAIRS,
    Endpoint,
    _schedule,
    check_tx_ready,
    fingerprint,
    next_round,
    read_trace,
    receiver_models,
    run_once,
    rx_delay,
    window_us,
)
from csi_lab.hardware.iq_mode import ModeError, ModeInfo, ModeTarget, ModeTransaction
from csi_lab.hardware.iq_wired import reserve_input_buffer
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed
from csi_lab.iq_schedule import BenchDocument

from . import iq_retained
from .iq_build_bench import BALANCE_TAIL, NO_ANNOUNCE, PRIORITY_TAIL, SHORT_TAIL
from .iq_build_retained import MARKERS as RETAINED_MARKERS
from .iq_build_retained import REQUIRED as RETAINED_REQUIRED
from .iq_first import collect as collect_first
from .iq_tx_latency import collect as collect_latency


def diagnostic_flags(plan):
    """Allow only the exact trace layout produced by the IFIRST build."""
    flags = {}
    for name in ("tx_latency", "no_announce", "first_anomaly", "retained_bench"):
        if name in plan:
            if plan[name] is not True:
                raise ValueError("台架诊断能力标识无效")
            flags[name] = True
    if flags.get("first_anomaly"):
        tail = plan.get("trace_tail")
        if (
            not isinstance(tail, list)
            or tuple(tail) != PRIORITY_TAIL
            or any(type(x) is not int for x in tail)
        ):
            raise ValueError("首个重组异常定位需要第二版优先暂存布局")
    return flags


def layout(local, tx, rx, reports, slots, rx_lead_us=0, *, tx_origin=None):
    if len(rx) not in (1, 2) or len({tx, *rx}) != 1 + len(rx):
        raise ValueError("请选择一块发射板和一至两块不同的接收板")
    rx_delay(rx_lead_us)
    details = {"rx_lead_us": rx_lead_us} if rx_lead_us else {}
    if tx_origin is not None:
        details["tx_origin"] = tx_origin
    manifests = {}
    for mac in [tx, *rx]:
        board = local.boards.get(mac)
        if not board or board.bridge or board.model not in ("C5", "S31"):
            raise ValueError("板卡未登记、承担桥接或不支持此接收模式")
        target = board.model.lower()
        if target not in manifests:
            manifests[target] = json.loads(
                (reports / f"{target}-pair.json").read_bytes()
            )
        pair = manifests[target]
        if (
            pair.get("target") != target
            or pair.get("sync_bench") is not True
            or board.csi_elf != pair["csi"]["elf_sha256"]
            or board.iq_elf != pair["iq"]["elf_sha256"]
            or not isinstance(pair["csi"]["commands"], list)
            or "@IPREP " not in pair["csi"]["commands"]
            or (mac != tx and "@ANCHOR " not in pair["iq"]["commands"])
        ):
            raise ValueError("台架镜像清单不匹配")
        if mac == tx:
            if NO_ANNOUNCE in pair["csi"]["commands"]:
                details["no_announce"] = True
            if "@ILAT " in pair["csi"]["commands"]:
                details["tx_latency"] = True
            if tx_origin is not None and "@IPREPC " not in pair["csi"]["commands"]:
                raise ValueError("发射镜像不支持 IPREPC 参考回调计时")
            if tx_origin is not None and "@IREADY " not in pair["csi"]["commands"]:
                raise ValueError("参考回调计时需要支持 IREADY 的发射镜像")
            continue
        if (NO_ANNOUNCE in pair["csi"]["commands"]) != bool(details.get("no_announce")):
            raise ValueError("同一台架的各板必须使用一致的自动心跳设置")
        if "retained_bench" in pair or {*RETAINED_MARKERS, "ERR IHGET"}.intersection(
            pair["iq"]["commands"]
        ):
            if (
                pair.get("retained_bench") is not True
                or board.model != "C5"
                or pair.get("iram_drain") is not True
                or not set(RETAINED_REQUIRED).issubset(pair["iq"]["commands"])
            ):
                raise ValueError("C5 缓存命令与清单不符")
            details["retained_bench"] = True
        pairs = pair.get("anchor_pairs", PAIRS)
        window_us(pairs)
        short = pairs == SHORT_PAIRS
        trace = pair.get("trace_plan") is True
        priority = pair.get("priority_plan") is True
        if "@IFIRST 1 " in pair["iq"]["commands"]:
            if board.model != "C5" or not priority or not trace:
                raise ValueError("重组定位需要第二版优先暂存的 C5 尾段诊断")
            details["first_anomaly"] = True
        if board.model == "S31":
            if (
                pair.get("s31_rx_bench") is not True
                or getattr(board, "iq_reset", None) != "uart_rts"
                or short
                or trace
                or priority
                or pair.get("anchor_tail")
            ):
                raise ValueError("S31 接收需要专用长窗台架镜像及已登记的 UART RTS 复位")
            if "@IREADY " not in manifests.get("c5", {}).get("csi", {}).get(
                "commands", []
            ):
                raise ValueError("混合双收需要支持 IREADY 的 C5 发射镜像")
            continue
        if priority and not trace:
            raise ValueError("优先暂存镜像缺少尾段诊断")
        if short or trace:
            tail = pair.get("anchor_tail")
            full_tail = PRIORITY_TAIL if priority else BALANCE_TAIL
            if (
                (short and trace)
                or tail != list(SHORT_TAIL if short else full_tail)
                or any(type(x) is not int for x in tail)
                or pair.get("anchor_ninth_pairs") != 8640
                or 116416 + 8640 + sum(tail) != pairs
            ):
                raise ValueError("接收镜像的尾段布局无效")
            if short:
                details["anchor_pairs"] = pairs
            else:
                details["trace_tail"] = tail
    # Preserve the original implicit S31 → C5+C5 submission-clock plan.
    # Both callback-clock layouts explicitly bind every endpoint's model.
    rx_models = [local.boards[m].model for m in rx]
    if tx_origin is not None or "S31" in rx_models:
        details.update(tx_model=local.boards[tx].model, rx_models=rx_models)
    plan = {
        **details,
        "tx": tx,
        "rx": rx,
        "center_hz": 2462000000,
        "rate_hz": RATE,
        "delay_us": DELAY_US,
        "schedule_us": _schedule(slots),
    }
    receiver_models(plan)
    return plan


def from_station(local, path, reports):
    """Import settings only. No command or serial data comes from the file."""
    if path.stat().st_size > 32768:
        raise ValueError("台架计划文件过大")
    doc = BenchDocument.model_validate_json(path.read_bytes())
    s = doc.station
    tx = s.tx.mac
    rx = [r.mac for r in s.rx]
    plan = layout(
        local, tx, rx, reports, s.slots_us, s.rx_lead_us, tx_origin=s.tx_origin
    )
    _station_hardware(local, plan)
    doc.match(plan)
    return {**plan, "published": doc.model_dump()}


def _station_hardware(local, plan):
    """A scheduled shot uses the long C5 profile, whichever board sends."""
    tx = local.boards[plan["tx"]]
    expected = "C5" if "S31" in receiver_models(plan) else "S31"
    if tx.model != expected or plan.get("trace_tail") != list(PRIORITY_TAIL):
        raise ValueError(f"导出计划要求 {expected} 发射和第二版优先暂存的 C5 长窗镜像")


def _check_sender(local, info):
    """Read-only RF readiness before either receiver is asked to switch."""
    board = local.boards[info.mac]
    with closing(local.open(local.resolve(board), speed(board.model, "csi"))) as port:
        port.timeout, port.write_timeout = 0.1, 0.5
        tx = Endpoint(port, info, board.model)
        tx.expect("csi")
        tx.send("IREADY")
        reply = tx.line()
    check_tx_ready(reply, board.model)


def preflight(local, plan, *, after=False, air=None):
    if "published" in plan:
        _station_hardware(local, plan)
        BenchDocument.model_validate(plan["published"]).match(plan)
    if receiver_models(plan) != tuple(local.boards[m].model for m in plan["rx"]) or (
        "tx_model" in plan and plan["tx_model"] != local.boards[plan["tx"]].model
    ):
        raise ValueError("已登记板卡与计划中的收发机型不符")
    seen = {}
    for mac in [plan["tx"], *plan["rx"]]:
        board = local.boards[mac]
        info = ModeInfo.parse(local.exchange(mac, b"MINFO\n", 2))
        if (
            info.mac != mac
            or not info.idle
            or info.state != "valid"
            or info.running != "csi"
            or info.running_elf != board.csi_elf
            or info.other_elf != board.iq_elf
        ):
            raise ModeError("需要全部板卡处于已核验、空闲的 CSI 槽")
        seen[mac] = asdict(info)
    if not after and ("S31" in receiver_models(plan) or "tx_origin" in plan):
        _check_sender(local, ModeInfo(**seen[plan["tx"]]))
    initial = {"plan": plan, "before": seen}
    if air is not None:
        from . import iq_air_read

        initial["air_probe"] = iq_air_read.identify(local, air)
    return initial


def save(path, data):
    with path.open("xb") as stream:
        if stream.write(data) != len(data):
            raise OSError("落盘不完整")
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != data:
        raise OSError("落盘后复读不一致")


def _save_receivers(dest, outcome):
    # Clear all raw fields before *any* write, even if the first disk write
    # fails. An exception must neither leak binary data into JSON nor drop
    # another receiver's otherwise recoverable payload.
    parts = {mac: item.pop("raw", b"") for mac, item in outcome["receivers"].items()}
    complete = True
    for mac, raw in parts.items():
        item = outcome["receivers"][mac]
        if not raw and not item.get("verified"):
            continue
        name = mac + (".iq8" if item.get("verified") else ".partial")
        item.update(bytes=len(raw), payload_sha256=hashlib.sha256(raw).hexdigest())
        try:
            if not raw:
                raise OSError("载荷缺失")
            save(dest / name, raw)
        except OSError:
            item["storage_error"] = "PAYLOAD_NOT_CONFIRMED"
            complete = False
        else:
            item["file"] = name
    return complete


def scoped_ticket(epoch, initial):
    """Bind the CLI preflight to its local Hub/Agent interlock."""
    return fingerprint(epoch)[:16] + "." + fingerprint([epoch, initial])


def _finish_retained(receivers, dest, report, *, bridge=None, allowed=None):
    """Check every held board before authorizing the first release."""
    outcome = report["round"]
    pending = {}
    report["retention"] = {}
    if outcome.get("stop_unconfirmed"):
        report["error"] = "STOP_UNCONFIRMED"
        return
    try:
        for ep in receivers:
            if ep.model != "C5":
                continue
            mac = ep.identity.mac
            if outcome["receivers"][mac].get("verified") is not True:
                # A failed capture may have no allocation. Never discard a
                # partial or ambiguous snapshot just to return to CSI.
                Endpoint.expect(ep, "iq")
                continue
            pending[mac] = ep
            report["retention"][mac] = iq_retained.verify(ep, dest, outcome)
        if "air_probe" in report and outcome.get("trigger_verified"):
            from . import iq_air_read

            if bridge is None or len(pending) != 1 or allowed is None:
                raise ValueError("无线核对缺少专用桥、接收端或授权")
            try:
                iq_air_read.compare(
                    bridge, next(iter(pending.values())), dest, report, allowed
                )
            except (ValueError, RuntimeError, OSError):
                report["error"] = "AIR_CHECK_UNCONFIRMED"
                return
        if pending:
            save(
                dest / "before-release.json",
                json.dumps(report, ensure_ascii=False, indent=2).encode(),
            )
        for mac, ep in pending.items():
            report["retention"][mac] = iq_retained.confirm_saved(ep, dest, outcome)
    except iq_retained.ReleaseUncertain:
        report["error"] = "RELEASE_UNCONFIRMED"
    except (ValueError, RuntimeError, OSError):
        report["error"] = "RETENTION_NOT_CONFIRMED"
    else:
        report.pop("recovery_deferred", None)


def execute(
    local,
    plan,
    ticket,
    dest,
    *,
    runner=run_once,
    epoch=None,
    release_saved=False,
    air=None,
):
    retained = plan.get("retained_bench") is True
    if release_saved is not retained:
        raise PermissionError("仅缓存台架实测须显式指定 --release-saved")
    if epoch is not None and not ticket.startswith(fingerprint(epoch)[:16] + "."):
        raise PermissionError("Hub 代次变化，请重新预检")
    if air is not None and (not retained or not epoch):
        raise PermissionError("无线核对须使用当前 Hub 代次和缓存台架")
    initial = preflight(local, plan, air=air)
    expected = (
        scoped_ticket(epoch, initial) if epoch is not None else fingerprint(initial)
    )
    if expected != ticket:
        raise PermissionError("预检后启动实例或计划发生变化")
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    run = uuid4().hex
    report = {**initial, "run_id": run, "restored": False}
    if epoch is not None:
        report["guard_epoch_sha256"] = fingerprint(epoch)
    save(dest / "reservation.json", json.dumps(report, indent=2).encode())
    tx, rx = plan["tx"], plan["rx"]
    targets = []
    for mac in rx:
        board = local.boards[mac]
        targets.append(
            ModeTarget(
                mac, initial["before"][mac]["boot"], "iq", board.csi_elf, board.iq_elf
            )
        )
    deadline = monotonic() + 55
    txn = ModeTransaction(
        local, generation=1, authorized=lambda: monotonic() < deadline
    )
    try:
        results = txn.switch(targets)
        report["switch"] = {mac: asdict(entry) for mac, entry in results.items()}
        if all(entry.status == "confirmed" for entry in results.values()):
            with ExitStack() as stack:

                def endpoint(info):
                    board = local.boards[info.mac]
                    wire = stack.enter_context(
                        closing(
                            local.open(
                                local.resolve(board), speed(board.model, info.running)
                            )
                        )
                    )
                    wire.timeout, wire.write_timeout = 0.1, 0.5
                    reserve_input_buffer(wire)
                    if retained and board.model == "C5" and info.running == "iq":
                        return iq_retained.HostEndpoint(wire, info, board.model)
                    return Endpoint(wire, info, board.model)

                s = plan["schedule_us"]
                bridge = None
                if air is not None:
                    bridge = endpoint(ModeInfo(**initial["air_probe"]["before"]))
                    bridge.expect("csi")
                sender = endpoint(ModeInfo(**initial["before"][tx]))
                receivers = [endpoint(results[mac].observed) for mac in rx]
                round_no = next_round(sender)
                if retained:
                    # From IARM onwards even an exception can leave a pinned
                    # sample. Do not switch slots before storage and IHFREE.
                    report["recovery_deferred"] = True
                outcome = runner(
                    sender,
                    receivers,
                    round_no=round_no,
                    plan_hash=fingerprint(plan),
                    run_id=run,
                    authorized=lambda: monotonic() < deadline,
                    data_us=tuple(x for x in (s[1], s[3]) if x),
                    pairs=plan.get("anchor_pairs", PAIRS),
                    rx_lead_us=plan.get("rx_lead_us", 0),
                    tx_origin=plan.get("tx_origin"),
                )
                if plan.get("tx_latency") is True:
                    collect_latency(sender, outcome, s)
                if "trace_tail" in plan:
                    for mac, receiver in zip(rx, receivers, strict=True):
                        if receiver.model != "C5":
                            continue
                        item = outcome["receivers"][mac]
                        read_trace(receiver, item, plan["trace_tail"])
                        if plan.get("first_anomaly"):
                            collect_first(
                                receiver, item, plan["trace_tail"], outcome["round_no"]
                            )
                report["round"] = outcome
                report["storage_confirmed"] = False
                report["storage_confirmed"] = _save_receivers(dest, outcome)
                if not report["storage_confirmed"]:
                    report["error"] = "PAYLOAD_NOT_CONFIRMED"
                    report["recovery_deferred"] = True
                elif retained:
                    _finish_retained(
                        receivers,
                        dest,
                        report,
                        bridge=bridge,
                        allowed=lambda: monotonic() < deadline,
                    )
    finally:
        try:
            if (
                txn.results
                and not report.get("recovery_deferred")
                and report.get("storage_confirmed") is not False
            ):
                # No further arm or trigger. Give a stalled shot a separate,
                # bounded opportunity to return the devices to their CSI slots.
                deadline = monotonic() + 65
                report["recovery"] = {
                    mac: asdict(entry) for mac, entry in txn.restore().items()
                }
                report["after"] = preflight(local, plan, after=True)["before"]
                report["restored"] = all(
                    entry.success for entry in txn.recovery.values()
                )
        finally:
            save(
                dest / "result.json",
                json.dumps(report, ensure_ascii=False, indent=2).encode(),
            )
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("bindings", type=Path)
    p.add_argument("--reports", type=Path, default=Path("output/iq-dual-bench"))
    p.add_argument("--station-plan", type=Path, help="从 IQ 已发布站次导入双收台架参数")
    p.add_argument("--tx")
    p.add_argument("--rx", nargs="+")
    p.add_argument("--slots", nargs="+", type=int)
    p.add_argument(
        "--tx-origin",
        choices=("reference_callback",),
        help="以参考帧成功回调为时隙起点。S31 发双 C5 收须同时指定 --rx-lead-us 100",
    )
    p.add_argument(
        "--rx-lead-us",
        type=int,
        default=None,
        help="提前启动接收 0–600 微秒，保留发射计划和时序判据",
    )
    p.add_argument("--epoch")
    p.add_argument(
        "--probe-via",
        help="额外核对冻结段，显式指定 C5 A 专用桥 MAC。执行时产生 CH11 单播",
    )
    p.add_argument("--bridge-report", type=Path, help="专用桥 c5-pair.json")
    p.add_argument(
        "--read-air-window",
        action="store_true",
        help="额外授权同一冻结段的整段 CH11 无线分窗补读",
    )
    p.add_argument(
        "--release-saved",
        action="store_true",
        help="仅 C5 缓存台架实测，允许文件与板端校验通过后单次释放",
    )
    p.add_argument("--out", type=Path)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--preflight", action="store_true")
    group.add_argument("--execute", metavar="PREFLIGHT_HASH")
    args = p.parse_args()
    local = LocalModes(
        Enrollment.model_validate_json(args.bindings.read_bytes()).devices
    )
    if args.station_plan:
        if any(
            x is not None
            for x in (args.tx, args.rx, args.slots, args.rx_lead_us, args.tx_origin)
        ):
            p.error("导入站次不允许覆盖收发板、时隙、计时起点或提前量")
        plan = from_station(local, args.station_plan, args.reports)
    else:
        if not args.tx or not args.rx:
            p.error("请指定 --station-plan 或同时指定 --tx 和 --rx")
        plan = layout(
            local,
            args.tx,
            args.rx,
            args.reports,
            args.slots or [2000],
            args.rx_lead_us or 0,
            tx_origin=args.tx_origin,
        )
    print(json.dumps(plan, ensure_ascii=not args.station_plan))
    air = None
    if (
        args.probe_via is not None
        or args.bridge_report is not None
        or args.read_air_window
    ):
        from . import iq_air_read

        air = iq_air_read.configuration(
            local,
            plan,
            args.reports,
            args.probe_via,
            args.bridge_report,
            full=args.read_air_window,
        )
        print(json.dumps(air))
    if args.release_saved != bool(args.execute and plan.get("retained_bench")):
        p.error("仅缓存台架 --execute 必须同时指定 --release-saved")
    if not args.preflight and not args.execute:
        return
    if not args.epoch or (args.execute and not args.out):
        p.error("需要当前 Hub --epoch，实测还须给出新的 --out 目录")
    with PortGuard(args.epoch):
        if args.preflight:
            print(scoped_ticket(args.epoch, preflight(local, plan, air=air)))
            return
        report = execute(
            local,
            plan,
            args.execute,
            args.out,
            epoch=args.epoch,
            release_saved=args.release_saved,
            air=air,
        )
        print(args.out / "result.json")
        if (
            (air is not None and not report.get("air_result", {}).get("verified"))
            or not report["restored"]
            or not report.get("round", {}).get("trigger_verified")
        ):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
