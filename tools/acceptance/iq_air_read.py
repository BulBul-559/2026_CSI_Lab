"""Bounded post-capture check of a C5 frozen buffer through a dedicated bridge.

One CH11 lab round only. No new trigger, no RF until storage and terminal TX
have been checked. The wired receiver retains ownership throughout. Never
retransmit a command, release a buffer or change slots in this module.
"""

import hashlib
import json
import re
from dataclasses import asdict
from time import monotonic

from csi_lab.board_info import SERIALS
from csi_lab.hardware import iq_air_window
from csi_lab.hardware.iq_anchor import Endpoint
from csi_lab.hardware.iq_blocks import BlockAssembler, EndReceipt, Segment, encode
from csi_lab.hardware.iq_mode import ModeInfo

from . import iq_retained

TTL_MS = 15000
PAYLOAD = 48
WINDOW_TTL_MS = 30000
WINDOW_SCOPE = "ch11-frozen-window/1"
SAMPLE_SCOPE = "ch11-frozen-three-blocks/1"


def configuration(local, plan, reports, via, bridge_report, *, full=False):
    """Validate both private manifests offline. Only C5 A can relay for C5 B."""
    from .iq_build_retained_radio import MARKERS

    if (
        not via
        or not bridge_report
        or plan.get("retained_bench") is not True
        or plan.get("no_announce") is not True
        or len(plan["rx"]) != 1
        or "published" in plan
        or via not in local.boards
        or via in [plan["tx"], *plan["rx"]]
    ):
        raise ValueError("无线核对需要一台独立的专用桥和单路缓存接收计划")
    tx = local.boards[plan["tx"]]
    leaf = local.boards[plan["rx"][0]]
    bridge = local.boards[via]
    if (
        not bridge.bridge
        or leaf.bridge
        or tx.bridge
        or (bridge.model, leaf.model, tx.model) != ("C5", "C5", "S31")
        or [SERIALS.get(b.serial) for b in (bridge, leaf, tx)] != [0, 1, 2]
    ):
        raise ValueError("此档固定为 S31 发射、C5 B 接收、C5 A 有线专用桥")
    receiver = json.loads((reports / "c5-pair.json").read_bytes())
    relay = json.loads(bridge_report.read_bytes())
    group = receiver.get("radio_group")
    if (
        not isinstance(group, str)
        or not re.fullmatch("[0-9a-f]{32}", group)
        or receiver.get("retained_bench") is not True
        or relay.get("mode_bench") is not True
        or relay.get("mode_group") != group
        or relay.get("sync_bench")
        or "ERR IHGET" not in receiver["iq"]["commands"]
        or "@WBR " not in relay["csi"]["commands"]
    ):
        raise ValueError("无线读回专用镜像或组编号不匹配")
    for board, pair, app in ((bridge, relay, "csi"), (leaf, receiver, "iq")):
        if full:
            from .iq_build_air_window import MARKERS as WINDOW_MARKERS

            if pair.get("air_window") is not True or not set(
                WINDOW_MARKERS[app]
            ).issubset(pair[app]["commands"]):
                raise ValueError("整段回传必须使用同一代分窗镜像")
        elif "air_window" in pair or any(
            "IHWINDOW " in marker for marker in pair[app]["commands"]
        ):
            raise ValueError("整段回传镜像需要显式选择 --read-air-window")
        if (
            pair.get("target") != "c5"
            or pair.get("radio_app") != app
            or pair.get("radio_group") != group
            or not set(MARKERS[app]).issubset(pair[app]["commands"])
            or pair["iq"]["elf_sha256"] != board.iq_elf
            or pair["csi"]["elf_sha256"] != board.csi_elf
            or board.csi_elf == board.iq_elf
        ):
            raise ValueError("无线核对要求可信的成对镜像和相同实验组")
    return {
        "via": via,
        "leaf": leaf.mac,
        "group": group,
        "ttl_ms": WINDOW_TTL_MS if full else TTL_MS,
        "scope": WINDOW_SCOPE if full else SAMPLE_SCOPE,
    }


def identify(local, config):
    board = local.boards[config["via"]]
    info = ModeInfo.parse(local.exchange(board.mac, b"MINFO\n", 2))
    if (
        not board.bridge
        or info.mac != board.mac
        or info.running != "csi"
        or not info.idle
        or info.state != "valid"
        or (info.running_elf, info.other_elf) != (board.csi_elf, board.iq_elf)
    ):
        raise ValueError("专用桥的启动状态或镜像不符")
    return {**config, "before": asdict(info)}


def _query(bridge, leaf, command, *, deadline, allowed):
    if not allowed() or monotonic() + 2.6 >= deadline:
        raise PermissionError("无线核对租约不足")
    bridge.send(f"WBR {bridge.identity.boot} {leaf} {command}")
    reply = bridge.line(2.6)
    prefix = f"@WBR {leaf} "
    if not reply.startswith(prefix) or not allowed() or monotonic() >= deadline:
        raise ValueError("桥接回执超时或目标不符")
    return reply[len(prefix) :]


def _sample(segment, key, query, data, result):
    for number in (0, segment.count // 2, segment.count - 1):
        offset = number * PAYLOAD
        raw = data[offset : offset + segment.length(offset)]
        frame = encode(segment, offset, raw)
        reply = query(f"IHPART {key} {segment.tag.hex()} {number}")
        if reply != f"@IHPART 1 {frame.hex()}":
            raise ValueError("无线片与串口原件不符")
        result["blocks"].append(
            {
                "index": number,
                "offset": offset,
                "bytes": len(raw),
                "frame_sha256": hashlib.sha256(frame).hexdigest(),
            }
        )


def compare(bridge: Endpoint, receiver: Endpoint, dest, report, allowed):
    from .iq_anchor import fingerprint

    binding, plan, outcome = report["air_probe"], report["plan"], report["round"]
    full = binding["scope"] == WINDOW_SCOPE
    ttl = WINDOW_TTL_MS if full else TTL_MS
    if (
        binding["before"] != asdict(bridge.identity)
        or binding["via"] != bridge.identity.mac
        or binding["ttl_ms"] != ttl
        or binding["scope"] not in (SAMPLE_SCOPE, WINDOW_SCOPE)
        or plan["rx"] != [binding["leaf"]]
        or binding["leaf"] != receiver.identity.mac
        or bridge.identity.mac in [plan["tx"], *plan["rx"]]
        or outcome.get("stop_unconfirmed")
        or outcome.get("trigger_verified") is not True
        or outcome["plan_hash"] != fingerprint(plan)
        or outcome["run_id"] != report["run_id"]
        or report.get("storage_confirmed") is not True
        or report.get("recovery_deferred") is not True
    ):
        raise ValueError("采集、停发、归档或桥接身份未确认")
    info, n, data, evidence = iq_retained._saved(receiver, dest, outcome)
    proof = report["retention"][info.mac]
    if proof != iq_retained.verify(receiver, dest, outcome):
        raise ValueError("冻结段已改变")
    bridge.expect("csi")
    crc = evidence["crc32"]
    segment = Segment(
        session=fingerprint(binding),
        run=report["run_id"],
        round_id=str(n),
        item=outcome["plan_hash"],
        segment=crc,
        device=info.mac,
        boot=info.boot,
        generation=1,
        size=len(data),
        payload=iq_air_window.PAYLOAD if full else PAYLOAD,
    )
    identity = f"{info.boot} {n}"
    key = f"{identity} {crc}"
    start = f"{key} {bridge.identity.mac} {ttl}"
    started = monotonic()
    end = started + ttl / 1000
    assembler = BlockAssembler(segment) if full else None
    result = report["air_result"] = {
        "verified": False,
        "closed": False,
        "full_transfer": False,
        "blocks": [],
        "segment_tag": segment.tag.hex(),
    }

    def query(cmd):
        return _query(bridge, info.mac, cmd, deadline=end, allowed=allowed)

    def check():
        if not allowed() or monotonic() >= end:
            raise PermissionError("无线缓存传输已到期")

    if not allowed():
        raise PermissionError("核对授权已过期")
    try:
        result["stage"] = "open"
        receiver.send(f"IHLINK {start}")
        if receiver.line(3) != f"@IHLINK 1 {start} READY":
            raise ValueError("板端未确认无线管理已恢复")
        expected = f"@IHOLD 1 {identity} DRAINED {len(data)} {crc} {crc} 1"
        result["stage"] = "hold_before"
        if query(f"IHOLD {identity}") != expected:
            raise ValueError("无线缓存状态与有线不符")
        result["stage"] = "range_checks"
        for block in proof["blocks"]:
            region = f"{identity} {block['offset']} {block['bytes']}"
            if query(f"IHCHECK {region}") != f"@IHCHECK 1 {region} {block['crc32']}":
                raise ValueError("首尾范围校验不符")
        result["stage"] = "windows" if full else "samples"
        if assembler is not None:
            iq_air_window.download(
                segment,
                assembler,
                query=query,
                read=bridge.wire.read,
                check=check,
                evidence=result,
            )
        else:
            _sample(segment, key, query, data, result)
        result["stage"] = "hold_after"
        if query(f"IHOLD {identity}") != expected:
            raise ValueError("无线核对后缓存已改变")
        result["stage"] = "close"
    except (OSError, RuntimeError, ValueError) as exc:
        result["failure"] = type(exc).__name__
        raise
    finally:
        result["link_elapsed_ms"] = round((monotonic() - started) * 1000, 3)
        # A lost IHLINK reply can still leave an active radio. The only
        # cleanup command is one local, round-bound shutdown on the receiver.
        if iq_retained._exchange(receiver, f"IHOFF {key}") != f"@IHOFF 1 {key}":
            raise ValueError("板端未确认无线管理已关闭")
        result["closed"] = True
    result["stage"] = "verify"
    bridge.expect("csi")
    if proof != iq_retained.verify(receiver, dest, outcome) or not allowed():
        raise ValueError("无线核对后原始回执或租约已改变")
    if assembler is not None:
        receipt = EndReceipt(segment.tag, segment.size, int(crc, 16))
        if assembler.verified(receipt) != data:
            raise ValueError("无线整段与有线原件不同")
        path = dest / "wireless.iq8"
        saved = assembler.save(path, receipt)
        if saved.sha256 != evidence["sha256"] or not allowed():
            raise ValueError("无线副本落盘后与有线原件不符或已过期")
        result.update(full_transfer=True, file=path.name, sha256=saved.sha256)
    result.update(verified=True, stage="done")
