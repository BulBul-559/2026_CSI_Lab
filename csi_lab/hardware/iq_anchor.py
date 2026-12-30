"""One explicitly authorized CH11 bench round. No automatic retries or persistent keys.

The caller exclusively owns the serial links, selected image pair, switch
transaction and durable destination. A hit means only receipt of the reference.
"""

import hashlib
import itertools
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from secrets import token_bytes
from threading import Event
from time import monotonic, sleep

from ..signal.iq_receipt import parse_receipt, verify_capture
from .iq_mode import ModeInfo
from .iq_sync import RoundReservation

PAIRS = 179456
SHORT_PAIRS = 163840
RATE = 20_000_000
DELAY_US = 50_000
ARM_MS = 5000


class CommandRejected(ValueError):
    """A complete negative acknowledgement, distinct from a lost reply."""


@dataclass(frozen=True)
class Endpoint:
    wire: object
    identity: ModeInfo
    model: str = "C5"

    def expect(self, app):
        if (
            not self.identity.idle
            or self.identity.state != "valid"
            or self.identity.running != app
        ):
            raise ValueError("应用状态不符")
        self.send("MINFO")
        if ModeInfo.parse(self.line(1.0).encode() + b"\n") != self.identity:
            raise ValueError("板卡在预检后发生变化")

    def send(self, line):
        raw = (line + "\n").encode("ascii")
        if self.wire.write(raw) != len(raw):
            raise OSError("UART 写入未完成")

    def line(self, seconds=1.0):
        end = monotonic() + seconds
        raw = bytearray()
        while monotonic() < end:
            data = self.wire.read_until(b"\n", 2049 - len(raw))
            raw.extend(data)
            if len(raw) > 2048:
                raise ValueError("回执过长")
            if raw.endswith(b"\n"):
                return raw.decode("ascii").rstrip("\r\n")
        raise TimeoutError("未在指定窗口收到完整回执")

    def request(self, line, expected):
        self.send(line)
        reply = self.line()
        if reply == expected:
            return
        verb = line.split()[0]
        reason = re.fullmatch(
            r"(?:@ERR|ERR IARM) ([A-Z0-9_]{1,24}|RATE_[0-9a-f]{1,8})", reply
        )
        if reason:
            raise CommandRejected(f"{verb} 被拒绝，原因 {reason[1]}")
        # A malformed reply may echo the private round token.
        raise ValueError(f"{verb} 台架应答不符")


def _schedule(data):
    if not (1 <= len(data) <= 2 and all(type(d) is int for d in data)):
        raise ValueError("台架支持一到两个单帧时隙")
    times = (1000, data[0], 3500, data[1] if len(data) > 1 else 0, 7000)
    active = [x for x in times if x]
    if not all(data) or any(b - a < 1000 for a, b in itertools.pairwise(active)):
        raise ValueError("台架时隙过近或与标记重叠")
    return times


def window_us(pairs):
    """Only predeclared bench profiles. Never infer a profile from the reply."""
    if type(pairs) is not int or pairs not in (PAIRS, SHORT_PAIRS):
        raise ValueError("未登记的双收采样长度")
    return pairs * 1_000_000 // RATE


def _validate_models(tx, rx, pairs):
    window_us(pairs)
    if tx in ("C5", "S31") and rx in (("C5",), ("C5", "C5")):
        return
    if tx != "C5" or rx not in (("C5", "S31"), ("S31", "C5")) or pairs != PAIRS:
        raise ValueError("混合双收仅支持 C5 发射、C5 和 S31 各一块接收完整长窗")


def receiver_models(plan):
    """Resolve the original C5 pair or an explicitly timed bench profile."""
    rx = plan.get("rx")
    if not isinstance(rx, (list, tuple)) or len(rx) not in (1, 2):
        raise ValueError("缺少台架接收端")
    pairs = plan.get("anchor_pairs", PAIRS)
    window_us(pairs)
    if "tx_latency" in plan and plan["tx_latency"] is not True:
        raise ValueError("发射计时能力标识无效")
    if "no_announce" in plan and plan["no_announce"] is not True:
        raise ValueError("台架心跳标识无效")
    if "retained_bench" in plan and (
        plan["retained_bench"] is not True
        or plan.get("no_announce") is not True
        or plan.get("first_anomaly") is not True
    ):
        raise ValueError("C5 缓存核验需要专用接收镜像和关闭自报的同步台架")
    if "first_anomaly" in plan and (
        plan["first_anomaly"] is not True
        or pairs != PAIRS
        or not isinstance(plan.get("trace_tail"), list)
        or len(plan["trace_tail"]) != 16
    ):
        raise ValueError("C5 重组定位标识或尾段布局无效")
    if "tx_origin" in plan and (
        plan["tx_origin"] != "reference_callback" or "rx_models" not in plan
    ):
        raise ValueError("参考回调计时需要显式声明两块接收板型号")
    if "tx_model" not in plan and "rx_models" not in plan:
        return ("C5",) * len(rx)
    models = plan.get("rx_models")
    if (
        not isinstance(models, list)
        or len(models) != len(rx)
        or plan.get("rate_hz") != RATE
        or plan.get("center_hz") != 2462000000
        or plan.get("delay_us") != DELAY_US
    ):
        raise ValueError("接收计划与台架配置不符")
    if "S31" not in models and not (
        plan.get("tx_model") == "S31"
        and models == ["C5", "C5"]
        and plan.get("tx_origin") == "reference_callback"
        and type(plan.get("rx_lead_us")) is int
        and plan.get("rx_lead_us") == 100
        and pairs == PAIRS
    ):
        raise ValueError("显式双 C5 接收只允许 S31 参考回调计时和 100 μs 提前量")
    _validate_models(plan.get("tx_model"), tuple(models), pairs)
    return tuple(models)


def check_window(receipt, pairs, model="C5"):
    window_us(pairs)
    parsed = parse_receipt(receipt, pairs, RATE)
    if parsed["board"] != model:
        raise ValueError(f"本轮必须由 {model} 接收")
    if model == "S31":
        # The timed DMA span skips the first node and includes the last one.
        if pairs != PAIRS or parsed["nodes"] != 90 or parsed["clock_pairs"] != 179454:
            raise ValueError("S31 DMA 节点数或计时跨度与预约长窗不符")
        return
    fields = receipt.split()
    if (
        fields[3] != ("16" if pairs == SHORT_PAIRS else "25")
        or not pairs <= int(fields[10]) < pairs + 32
        or abs(int(fields[12]) - 12 * pairs) > 512
    ):
        raise ValueError("采样步数、停止位置或耗时与预约窗口不符")


def rx_delay(lead_us):
    """Fixed before preflight. Account for callback and capture setup on C5."""
    if type(lead_us) is not int or not 0 <= lead_us <= 600:
        raise ValueError("接收提前量须为 0 至 600 微秒的整数")
    return DELAY_US - lead_us


def _receiver(rx, n, deadline, result, pairs, delay, go, early):
    # Keep the original tail on a transport error. Never invent missing bytes.
    partial = bytearray()
    try:
        evidence = rx.line(max(0, deadline - monotonic()))
        if not go.is_set():
            early.set()
            raise ValueError("发射前接收端已返回数据")
        match = re.fullmatch(rf"@ANCHOR {n} (\d+) (\d+) (\d+) CSI_REQUIRED", evidence)
        if not match:
            raise ValueError("缺少本轮无线参考回执")
        tick, cb, proxy = map(int, match.groups())
        if tick >= 2**32 or not 0 <= cb < proxy < 2**63:
            raise ValueError("无线参考时间域无效")
        result.update(
            anchor=True,
            rx_ctrl_us=tick,
            callback_us=cb,
            proxy_us=proxy,
            proxy_delay_us=proxy - cb,
            proxy_calibrated=False,
        )
        receipt = rx.line(2.0)
        result["receipt"] = receipt
        check_window(receipt, pairs, rx.model)
        end = monotonic() + 5
        while len(partial) < pairs * 2:
            if monotonic() >= end:
                raise TimeoutError("IQ 回传不完整")
            partial.extend(rx.wire.read(min(pairs * 2 - len(partial), 65536)))
        result.update(verify_capture(bytes(partial), receipt, pairs, RATE))
        rx.expect("iq")
        if not delay <= proxy - cb <= delay + 100:
            raise ValueError("射频接管超出预约时间")
        result["verified"] = True
    except (ValueError, RuntimeError, OSError) as exc:
        if not go.is_set():
            early.set()
        result["error"] = str(exc)[:240]
    finally:
        result["raw"] = bytes(partial)


def _diagnostic(tx, command, end):
    """Never restart the polling budget while waiting for a failed TX to settle."""
    if monotonic() >= end:
        raise TimeoutError("发射确认超时")
    tx.send(command)
    left = end - monotonic()
    if left <= 0:
        raise TimeoutError("发射确认超时")
    reply = tx.line(min(1.0, left))
    if monotonic() >= end:
        raise TimeoutError("发射确认超时")
    return reply


def _terminal_status(tx, n, count, result, end):
    # A failed round can still hold the radio until the quiet interval ends.
    # Keep the entire failed prefix immutable. Only the lock may change.
    failed = None
    while True:
        reply = _diagnostic(tx, "ISTAT", end)
        match = re.fullmatch(
            rf"@ISTAT {n} ([a-z]+) ([0-6]) ([0-6]) {count} ([A-Z_-]{{1,24}}) (held|home|isolated)",
            reply,
        )
        if not match or not int(match[3]) <= int(match[2]) <= count:
            raise ValueError("发射状态回执无效")
        phase, queued, _, reason, lock = match.groups()
        prefix = reply.rsplit(" ", 1)[0]
        if failed is not None and prefix != failed:
            raise ValueError("发射失败状态发生变化，停止读取")
        result["tx_status"] = reply
        if reply == f"@ISTAT {n} done {count} {count} {count} - home":
            return None
        if phase == "failed" and lock != "isolated":
            if lock == "home":
                return int(queued)
            failed = prefix
        elif (
            lock != "held" or phase not in ("ready", "active", "done") or reason != "-"
        ):
            raise ValueError("发射未按预约完成或未归还 CSI")
        sleep(min(0.02, max(0.0, end - monotonic())))


def _timing(tx, n, times, result, tx_origin=None):
    expected = [("R", 0, 0)] + [
        (key, slot, DELAY_US + t)
        for (key, slot), t in zip(
            (("A", 0), ("D", 1), ("V", 0), ("D", 2), ("B", 0)), times, strict=True
        )
        if t
    ]
    end = monotonic() + 2
    # ITIME always uses R submission as zero. Only the later targets move.
    offset = 0
    failed_count = _terminal_status(tx, n, len(expected), result, end)
    if failed_count is not None:
        # Keep diagnostic evidence separate from successful timings.
        diagnostics = result["failed_times"] = []
        for i, (kind, slot, target) in enumerate(expected[:failed_count]):
            target += offset
            row = _diagnostic(tx, f"ITIME {i}", end)
            if not re.fullmatch(
                rf"@ITIME {n} {i} {kind} {slot} {i} {target} -?\d{{1,10}} -?\d{{1,10}} -?[01]",
                row,
            ):
                break
            diagnostics.append(row)
            if not i and tx_origin == "reference_callback":
                submitted, callback, ok = map(int, row.split()[-3:])
                if submitted or ok != 1 or not 0 <= callback <= 4000:
                    break
                offset = callback
        raise ValueError("发射未按预约完成或未归还 CSI")
    for i, (kind, slot, target) in enumerate(expected):
        target += offset
        tx.send(f"ITIME {i}")
        match = re.fullmatch(
            rf"@ITIME {n} {i} {kind} {slot} {i} {target} (\d+) (\d+) 1", tx.line()
        )
        if not match:
            raise ValueError("发射时序不属于本轮")
        submitted, callback = map(int, match.groups())
        if not target <= submitted <= target + (
            0 if i == 0 else 200
        ) or not submitted <= callback <= target + (4000 if i == 0 else 500):
            raise ValueError("发射入队或确认超出预约时间")
        if not i and tx_origin == "reference_callback":
            offset = callback
        result["times"].append(
            {
                "kind": kind,
                "slot": slot,
                "seq": i,
                "scheduled_us": target,
                "submitted_us": submitted,
                "callback_us": callback,
            }
        )
    tx.expect("csi")


def run_once(
    tx,
    receivers,
    *,
    round_no,
    plan_hash,
    run_id,
    authorized,
    data_us=(2000,),
    pairs=PAIRS,
    rx_lead_us=0,
    tx_origin=None,
):
    """Wait on UART in parallel. A callback or energy alone never verifies an event."""
    times = _schedule(data_us)
    delay = rx_delay(rx_lead_us)
    members = tuple((x.identity.mac, x.identity.boot) for x in [tx, *receivers])
    if (
        not 1 <= len(receivers) <= 2
        or type(round_no) is not int
        or not 1 <= round_no <= 2_147_483_647
    ):
        raise ValueError("轮次或接收端数量无效")
    if len({id(p.wire) for p in [tx, *receivers]}) != len(members):
        raise ValueError("多块设备不能共用同一串口")
    _validate_models(tx.model, tuple(r.model for r in receivers), pairs)
    if tx_origin is not None and (
        tx_origin != "reference_callback"
        or not (
            any(r.model == "S31" for r in receivers)
            or (
                tx.model == "S31"
                and len(receivers) == 2
                and pairs == PAIRS
                and rx_lead_us == 100
            )
        )
    ):
        raise ValueError("参考回调计时需要混合双收或 S31 发、双 C5 长窗提前 100 μs")
    prepare = "IPREPC" if tx_origin else "IPREP"
    reservation = RoundReservation(
        run_id,
        plan_hash,
        round_no,
        round_no,
        tx.identity.mac,
        members,
        DELAY_US,
        window_us(pairs),
    )
    token = reservation.tag(token_bytes(32)).hex()
    if not authorized():
        raise PermissionError("本轮未明确授权")
    tx.expect("csi")
    for rx in receivers:
        rx.expect("iq")
    n = round_no
    src = tx.identity.mac
    key = f"{tx.identity.boot} {src} {n}"
    result = {
        "round_no": n,
        "token_sha256": hashlib.sha256(bytes.fromhex(token)).hexdigest(),
        "plan_hash": plan_hash,
        "run_id": run_id,
        "members": dict(members),
        "times": [],
        "sent": False,
        "trigger_verified": False,
        "same_event_verified": False,
        "aligned": False,
        "receivers": {
            p.identity.mac: {"anchor": False, "verified": False} for p in receivers
        },
    }
    targets = " ".join(map(str, times))
    prepared = False
    deadline = monotonic() + ARM_MS / 1000
    with ThreadPoolExecutor(max_workers=len(receivers)) as pool:
        try:
            if not authorized():
                raise PermissionError("预约前授权过期")
            prepared = True
            try:
                tx.request(
                    f"{prepare} {key} {token} 11 {DELAY_US} {ARM_MS} {targets}",
                    f"@{prepare} {n}",
                )
            except CommandRejected:
                prepared = False
                raise
            futures = []
            go, early = Event(), Event()
            for rx in receivers:
                if early.is_set():
                    raise ValueError("接收端提前退出，本轮取消")
                if not authorized() or monotonic() + 0.5 >= deadline:
                    raise PermissionError("武装授权已过期")
                boot = rx.identity.boot
                rx.request(
                    f"IARM {boot} {src} {n} {token} {delay} {ARM_MS}",
                    f"IARMED {boot} {n}",
                )
                futures.append(
                    pool.submit(
                        _receiver,
                        rx,
                        n,
                        deadline + 2,
                        result["receivers"][rx.identity.mac],
                        pairs,
                        delay,
                        go,
                        early,
                    )
                )
            if not authorized() or monotonic() + 0.5 >= deadline:
                raise PermissionError("发射前授权已过期")
            # A completed IARM has no valid second reply before IGO. Include
            # pending bytes if a serial reader hasn't yet consumed that line.
            if (
                any(rx.wire.in_waiting for rx in receivers)
                or early.is_set()
                or any(f.done() for f in futures)
            ):
                raise ValueError("发射前接收端已退出或收到意外数据")
            # Driver reads can block. A stop during that last poll must not
            # turn a previously valid reservation into a new transmit.
            if not authorized() or monotonic() + 0.5 >= deadline:
                raise PermissionError("发射前授权已过期")
            go.set()
            result["sent"] = True
            tx.request(f"IGO {key}", f"@IGO {n}")
            sleep(DELAY_US / 1e6 + 0.012)
            _timing(tx, n, times, result, tx_origin)
            prepared = False
            for future in futures:
                future.result()
            result["trigger_verified"] = all(
                item["verified"] for item in result["receivers"].values()
            )
        except (ValueError, RuntimeError, OSError) as exc:
            result["error"] = str(exc)[:240]
        finally:
            if prepared:
                try:
                    tx.request(f"ISTOP {key}", f"@ISTOP {n}")
                except (ValueError, RuntimeError, OSError):
                    result["stop_unconfirmed"] = True
    return result


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def next_round(tx):
    tx.expect("csi")
    tx.send("ISTAT")
    reply = re.fullmatch(
        r"@ISTAT (\d+) (?:idle|done|failed|stopped) \d+ \d+ \d+ [A-Za-z0-9_-]+ home",
        tx.line(),
    )
    if not reply or int(reply[1]) >= 2147483647:
        raise ValueError("发射端尚未归还 CSI 或轮号耗尽")
    return int(reply[1]) + 1


def read_trace(receiver, item, tail):
    """Read a failed IARM's frozen job table before restoring CSI, never re-arm."""
    receipt = item.get("receipt", "")
    match = re.match(rf"IQ8CHAIN {PAIRS} step ([0-9]{{1,2}}) ready ", receipt)
    if (
        item.get("verified")
        or item.get("raw")
        or not item.get("anchor")
        or not match
        or not re.search(r" check [01] signature [01] ", receipt)
        or " check 1 signature 1 " in receipt
    ):
        return
    step = int(match[1])
    target = PAIRS - sum(tail)
    rows = []
    try:
        end = monotonic() + 1.5
        for i, length in enumerate(tail):
            if monotonic() >= end:
                raise TimeoutError("诊断读取超时")
            receiver.send(f"ITRACE {i}")
            state = "DONE" if step > i + 9 else "FAIL" if step == i + 9 else "SKIP"
            row = re.fullmatch(
                rf"@ITRACE 1 {step} {i} {state} {target} {length} "
                rf"([0-9]{{1,10}}) (NA|-?[0-9]{{1,10}}) ([0-9]{{1,10}}) "
                rf"([0-9]{{1,10}}) {2 * (length + 32)} ([01])",
                receiver.line(min(0.3, end - monotonic())),
            )
            if not row:
                raise ValueError(f"尾段 {i} 诊断与本轮回执或布局不符")
            ready, edge, size, staged = map(int, row.group(1, 3, 4, 5))
            slack = target - ready if ready else None
            if row[2] != ("NA" if slack is None else str(slack)):
                raise ValueError(f"尾段 {i} 余量与就绪位置不符")
            rows.append(
                {
                    "index": i,
                    "state": state,
                    "target": target,
                    "length": length,
                    "ready": ready,
                    "slack": slack,
                    "edge": edge,
                    "bytes": size,
                    "expected": 2 * (length + 32),
                    "staged": bool(staged),
                }
            )
            target += length
        item["trace"] = rows
    except (ValueError, RuntimeError, OSError) as exc:
        item["trace_error"] = str(exc)[:160]


def check_tx_ready(reply, model):
    # v6.1, WIFI_PROTOCOL_11AX = 0x40, WIFI_BW20 = 1. The final two
    # fields describe the previous reservation and are not a current fault.
    match = re.fullmatch(
        r"@IREADY ([A-Z_]{1,24}) 0 11 0 (-?\d{1,7}) 0 0 0 (\d{1,3}) 0 1 "
        r"[A-Z_]{1,24} [0-9a-f]{1,8}",
        reply,
    )
    if not (
        match
        and match[1] == "OK"
        and -10000 <= int(match[2]) <= 80000
        and int(match[3]) <= 255
        and int(match[3]) & 0x40
    ):
        reason = re.match(r"^@IREADY ([A-Z_]{1,24}) ", reply)
        code = reason[1] if reason and reason[1] != "OK" else "HE20"
        raise ValueError(f"{model} 发射板未通过 CH11 就绪检查（{code}），未切换接收板")
