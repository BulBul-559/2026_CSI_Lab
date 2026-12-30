"""One opt-in CH11 bench round on three enrolled, quiet, local UARTs.

The caller owns the exclusive lease, one-use consent and durable archive.
An accepted trigger alone never proves that two captures contain the same event.
"""

import hashlib
import re
import sqlite3
from contextlib import ExitStack, closing
from copy import deepcopy
from dataclasses import asdict
from time import monotonic
from uuid import UUID

from .hardware.iq_anchor import (
    DELAY_US,
    PAIRS,
    RATE,
    Endpoint,
    _schedule,
    check_tx_ready,
    fingerprint,
    next_round,
    read_trace,
    receiver_models,
    run_once,
)
from .hardware.iq_first import collect as collect_first
from .hardware.iq_mode import ModeInfo, ModeTarget, ModeTransaction
from .hardware.iq_tx_latency import collect as collect_latency
from .hardware.iq_wired import reserve_input_buffer
from .hardware.port_guard import PortGuard
from .http import Problem
from .iq_local import LocalModes, speed
from .iq_modes import ModeService
from .iq_schedule import BenchDocument
from .iq_station_binding import STATION_TAIL as PRIORITY_TAIL

_FAILURES = (OSError, ValueError, RuntimeError, sqlite3.Error, Problem)

# Exact application ELF identities from iq-dual-bench-quiet, including the
# inactive slot. Refuse the retained, wireless and direct-readout variants.
QUIET = {
    "C5": (
        "8a694083e2867da591b02a7c0c73eb48e6a620225fdf88ece3110374f833a8af",
        "98b1e3ab1d9432482da6bf6741999cfa6ef9d32cb960604bb39762fc50a80b62",
        "software",
    ),
    "S31": (
        "c5efc1b72849af7aced2552a31aaedd020511c185a615c3f5583193fe6997723",
        "4a37a1a6c917591f7dbeb70c99d941b3c3df95151028977486a0cc5b17f9a7f8",
        "uart_rts",
    ),
}


def quiet_plan(document: BenchDocument) -> dict:
    """Recompile a published station into the same JSON contract as the bench CLI."""
    if isinstance(document, BenchDocument):
        document = document.model_dump()
    doc = BenchDocument.model_validate(document)
    station = doc.station
    plan = {
        "tx": station.tx.mac,
        "rx": [lane.mac for lane in station.rx],
        "center_hz": station.center_hz,
        "rate_hz": RATE,
        "delay_us": DELAY_US,
        "schedule_us": list(_schedule(station.slots_us)),
        "rx_lead_us": station.rx_lead_us,
        "trace_tail": list(PRIORITY_TAIL),
        "no_announce": True,
        "tx_latency": True,
        "first_anomaly": True,
        "published": doc.model_dump(),
    }
    if station.tx_model is not None:
        if station.tx_origin != "reference_callback":
            raise ValueError("显式板型计划仅支持参考发送回调计时")
        plan.update(
            tx_model=station.tx_model,
            tx_origin=station.tx_origin,
            rx_models=station.rx_models,
        )
    receiver_models(plan)
    doc.match(plan)
    return plan


def _payloads(outcome):
    """Detach both byte strings before persistence, including incomplete captures."""
    parts = {}
    if "error" in outcome:
        outcome["error"] = "ANCHOR_TRANSACTION_FAILED"
    for mac, item in outcome["receivers"].items():
        raw = item.pop("raw", b"")
        if raw:
            parts[mac] = raw
            item.update(bytes=len(raw), payload_sha256=hashlib.sha256(raw).hexdigest())
        # Never copy an echoed command, private token or driver path into a Hub
        # error. Normal snapshot headers contain only bounded ASCII fields.
        if "error" in item:
            item["error"] = "RECEIVER_UNVERIFIED"
        if "trace_error" in item:
            item["trace_error"] = "ITRACE_READ_FAILED"
        if "receipt" in item and not re.fullmatch(
            r"(?:DATA|IQ8CHAIN)(?: [a-zA-Z0-9_-]{1,32})+", item["receipt"]
        ):
            del item["receipt"]
            item["verified"] = False
            outcome["trigger_verified"] = False
    return parts


def _known_terminal(outcome, slots):
    if outcome.get("stop_unconfirmed"):
        return False
    if not outcome["sent"]:
        return True
    count = 1 + sum(bool(t) for t in slots)
    return bool(
        re.fullmatch(
            rf"@ISTAT {outcome['round_no']} (done|failed) [0-6] [0-6] {count} [A-Z_-]{{1,24}} home",
            outcome.get("tx_status", ""),
        )
    )


class AnchorAdapter:
    def __init__(self, modes: ModeService):
        self.modes = modes
        self.local = modes.transport
        if not isinstance(self.local, LocalModes) or not isinstance(
            self.local.lock, PortGuard
        ):
            raise TypeError("主动双收需要本机登记和串口互斥保护")

    def _layout(self, document):
        plan = quiet_plan(document)
        roles = [plan.get("tx_model", "S31"), *receiver_models(plan)]
        for mac, model in zip([plan["tx"], *plan["rx"]], roles, strict=True):
            board = self.local.boards.get(mac)
            binding = self.modes.binding({"physical_id": mac, "model": model})
            if (
                not board
                or not binding
                or board.mac != mac
                or board.model != model
                or board.bridge
                or binding.bridge
                or binding.via
                or (board.csi_elf, board.iq_elf, board.iq_reset) != QUIET[model]
                or (binding.csi_elf, binding.iq_elf) != QUIET[model][:2]
            ):
                raise ValueError("仅支持完整登记的独立有线静默双槽台架")
        return plan

    def supports(self, document):
        """Registration checks only. No port enumeration, opening or board reads."""
        try:
            self._layout(document)
        except ValueError:
            return False
        return True

    def _open(self, stack, info):
        board = self.local.boards[info.mac]
        wire = stack.enter_context(
            closing(
                self.local.open(
                    self.local.resolve(board), speed(board.model, info.running)
                )
            )
        )
        wire.timeout, wire.write_timeout = 0.1, 0.5
        reserve_input_buffer(wire)
        return Endpoint(wire, info, board.model)

    def _inspect(self, plan, allowed):
        seen = {}
        for mac in (plan["tx"], *plan["rx"]):
            board = self.local.boards[mac]
            info = ModeInfo.parse(
                self.local.guarded_exchange(mac, b"MINFO\n", 2.0, allowed)
            )
            if (
                info.mac != mac
                or not info.idle
                or info.state != "valid"
                or info.running != "csi"
                or (info.running_elf, info.other_elf) != QUIET[board.model][:2]
            ):
                raise ValueError("请确认三块板均处于已核验的空闲 CSI 槽")
            seen[mac] = asdict(info)
        return seen

    def check(self, document):
        """Read identities, terminal status and callback-capable TX readiness."""
        plan = self._layout(document)
        seen = self._inspect(plan, lambda: not self.modes.stopping.is_set())
        with self.local.lock, ExitStack() as stack:
            sender = self._open(stack, ModeInfo(**seen[plan["tx"]]))
            n = next_round(sender)
            if sender.model == "C5" or plan.get("tx_origin") == "reference_callback":
                sender.send("IREADY")
                check_tx_ready(sender.line(), sender.model)
        return {"plan": plan, "before": seen, "next_round": n}

    def _capture(self, report, allowed, owner, reserve, save):
        plan, switched = report["plan"], report["switch"]
        slots = plan["schedule_us"]
        with self.local.lock, ExitStack() as stack:
            sender = self._open(stack, ModeInfo(**report["before"][plan["tx"]]))
            receivers = [
                self._open(stack, ModeInfo(**switched[mac]["observed"]))
                for mac in plan["rx"]
            ]
            if next_round(sender) != report["next_round"]:
                raise ValueError("预检后发射轮号已改变")
            if not allowed():
                raise PermissionError("本轮授权已失效")
            reserve(deepcopy(report))
            if not allowed():
                raise PermissionError("登记后本轮授权已失效")
            # Until completion is proven a write could have reached the board.
            report["recovery_deferred"] = True
            outcome = run_once(
                sender,
                receivers,
                round_no=report["next_round"],
                plan_hash=fingerprint(plan),
                run_id=UUID(report["run_id"]).hex,
                authorized=allowed,
                data_us=tuple(t for t in (slots[1], slots[3]) if t),
                pairs=PAIRS,
                rx_lead_us=plan["rx_lead_us"],
                tx_origin=plan.get("tx_origin"),
            )
            if owner():
                collect_latency(sender, outcome, slots)
                for rx in receivers:
                    if rx.model == "C5":
                        item = outcome["receivers"][rx.identity.mac]
                        read_trace(rx, item, plan["trace_tail"])
                        collect_first(rx, item, plan["trace_tail"], outcome["round_no"])
            payloads = _payloads(outcome)
            report["round"] = outcome
            report["storage_confirmed"] = False
            try:
                save(deepcopy(report), payloads)
            except _FAILURES:
                report["error"] = "PAYLOAD_NOT_CONFIRMED"
                return
            report["storage_confirmed"] = True
            if not owner():
                report["error"] = "IQ_LEASE_LOST"
                return
            if not _known_terminal(outcome, slots):
                report["error"] = "TX_UNCONFIRMED"
                return
            if not outcome["trigger_verified"]:
                report["error"] = "TRIGGER_UNVERIFIED"
            # A failed drain, lost endpoint or reboot requires manual isolation.
            sender.expect("csi")
            for rx in receivers:
                rx.expect("iq")
            report.pop("recovery_deferred")

    def execute(
        self, document, preflight, *, run_id, authorized, owns_lease, reserve, save
    ):
        """One attempted round. Never resume an interrupted reservation or retry IGO."""
        run_id = str(UUID(str(run_id)))
        deadline = monotonic() + 55
        restoring = False

        def owner():
            try:
                return not self.modes.stopping.is_set() and owns_lease() is True
            except _FAILURES:
                return False

        def allowed():
            try:
                return (
                    owner()
                    and (restoring or authorized() is True)
                    and monotonic() < deadline
                )
            except _FAILURES:
                return False

        if not allowed():
            raise PermissionError("本轮未获授权")
        initial = self.check(document)
        if fingerprint(preflight) != fingerprint(initial):
            raise PermissionError("板卡启动实例、计划或发射轮号已改变")
        report = {**initial, "run_id": run_id, "restored": False}
        plan = report["plan"]
        before = report["before"]
        targets = [
            ModeTarget(
                mac,
                before[mac]["boot"],
                "iq",
                before[mac]["running_elf"],
                before[mac]["other_elf"],
            )
            for mac in plan["rx"]
        ]
        txn = ModeTransaction(self.local, generation=1, authorized=allowed)
        try:
            switched = txn.switch(targets)
            report["switch"] = {mac: asdict(r) for mac, r in switched.items()}
            if all(r.status == "confirmed" for r in switched.values()):
                self._capture(report, allowed, owner, reserve, save)
            else:
                report["error"] = "SWITCH_FAILED"
        except _FAILURES:
            report["error"] = "ANCHOR_EXECUTION_FAILED"
        finally:
            restoring = True
            deadline = monotonic() + 65
            if txn.results and allowed() and not report.get("recovery_deferred"):
                try:
                    recovery = txn.restore()
                    report["recovery"] = {mac: asdict(r) for mac, r in recovery.items()}
                    after = self._inspect(plan, allowed)
                    report["after"] = after
                    report["restored"] = (
                        after[plan["tx"]] == before[plan["tx"]]
                        and all(
                            r.status == "confirmed"
                            and asdict(r.observed) == after[mac]
                            and after[mac]["boot"] != before[mac]["boot"]
                            for mac, r in recovery.items()
                        )
                        and all(
                            entry.status not in ("isolated", "committing")
                            and (entry.status != "confirmed" or mac in recovery)
                            for mac, entry in txn.results.items()
                        )
                    )
                except _FAILURES:
                    report["error"] = "RESTORE_UNCONFIRMED"
            if not report["restored"]:
                report["recovery_deferred"] = True
                report.setdefault("error", "RESTORE_UNCONFIRMED")
        return report
