"""Opt-in CH11 IQW1. One named receiver, one reserved bridge, one durable segment."""

import hashlib
import math
import re
import zlib
from contextlib import closing
from time import sleep

from .board_info import SERIALS
from .hardware import iq_air_window as windows
from .hardware.iq_anchor import Endpoint
from .hardware.iq_blocks import Segment
from .hardware.iq_mode import ModeInfo
from .hardware.iq_remote import READ_SECONDS, FrozenSnapshot
from .hardware.iq_wired import reserve_input_buffer
from .iq_local import speed

PROFILE = "c5-iq8-20m-179456"
CENTER = 2_462_000_000
ELFS = {
    "bridge_csi_elf": "66e33a5b4d873ac264eb7d7b458f448da762ec96b122b4e6d10a890d54dea669",
    "bridge_iq_elf": "1d87b7be4380ab87f36eccad203250a32d8c70dea3ec82289795b569308838b1",
    "csi_elf": "06df5b0ab988e1f34987166f51dfc63e0654e54f5a9aec30d064e6e06590a855",
    "iq_elf": "aa09da70ca07aa154a108d8474517751a660572566fe03902e7245a3ffdc7472",
}


def validate(local, profile):
    leaf = local.leaves.get(profile.physical_id)
    bridge = leaf and local.boards.get(leaf.via)
    if not (
        leaf
        and leaf.mac == profile.physical_id
        and bridge
        and bridge.bridge
        and bridge.mac == leaf.via
        and bridge.model == leaf.model == "C5"
        and bridge.iq_reset == "software"
        and SERIALS.get(bridge.serial) == 0
        and profile.profile == PROFILE
        and profile.center_hz == CENTER
        and profile.readout == "iqw1"
        and not profile.order_verified
        and not profile.silence_verified
        and profile.iq_elf == leaf.iq_elf == ELFS["iq_elf"]
        and leaf.csi_elf == ELFS["csi_elf"]
        and bridge.csi_elf == ELFS["bridge_csi_elf"]
        and bridge.iq_elf == ELFS["bridge_iq_elf"]
    ):
        raise ValueError("IQW1 仅开放已核对的 C5 双应用、专用桥和 CH11 单次试验监听")
    return leaf


def _binding(meta, proof, crc):
    # The firmware addresses the held segment by its capture CRC. The host
    # additionally binds the bridge boot and the immutable archive segment ID.
    return Segment(
        f"{meta['bridge_mac']}/{meta['bridge_boot_id']}/{proof['segment_id']}",
        proof["run_id"],
        "1",
        proof["item_id"],
        crc,
        meta["physical_id"],
        meta["boot_id"],
        1,
        windows.SIZE,
        windows.PAYLOAD,
    )


def _bridge(local, meta):
    via = meta["bridge_mac"]
    observed = local.observed.get(via)
    if (
        not observed
        or observed.mac != via
        or observed.boot != meta["bridge_boot_id"]
        or observed.running != "csi"
        or observed.running_elf != ELFS["bridge_csi_elf"]
        or observed.other_elf != ELFS["bridge_iq_elf"]
        or local.routes.get(meta["physical_id"]) != observed.boot
    ):
        raise ValueError("IQW1 桥接板在预检后已改变")
    return observed


def confirm(local, meta, info, allowed):
    if (
        ModeInfo.parse(local.guarded_exchange(info.mac, b"MINFO\n", 2.0, allowed))
        != info
    ):
        raise ValueError("IQW1 接收板身份或启动标识发生变化")
    _bridge(local, meta)


def capture(local, info, allowed, meta, journal, error_type):
    proof = journal.begin(1)
    meta["segment_id"] = proof["segment_id"]
    wire = {"run_id": journal.run_id.replace("-", ""), "round_no": 1}
    proof.update(wire=wire, released=False, identity_confirmed=False)
    delivered = False
    shot = None
    try:
        board = local.boards[meta["bridge_mac"]]
        with (
            local.lock,
            closing(local.open(local.resolve(board), speed("C5", "csi"))) as port,
        ):
            port.timeout, port.write_timeout = 0.1, 0.5
            reserve_input_buffer(port)
            ep = Endpoint(port, _bridge(local, meta))
            ep.expect("csi")
            shot = FrozenSnapshot(ep, info, wire, allowed, wait=sleep)
            journal.reserve(meta, proof)
            raw = shot.read(lambda crc: _binding(meta, proof, crc))
            shot.verify_held()
            proof["tag"] = shot.reader.segment.tag.hex()
            proof["sha256"] = shot.digest
            meta.update(
                segment_tag=proof["tag"],
                verified=True,
                trigger_requested=True,
                bytes_received=len(raw),
                receipt=wire["status_before"],
                crc32=wire["status_before"]["crc32"],
                sha256=shot.digest,
            )
            delivered = True
            yield raw, meta
            saved = journal.saved
            journal.require_saved(shot.reader, shot.digest)
            shot.release(saved)
            proof["released"] = True
        if not allowed():
            raise PermissionError("IQW1 租约已失效")
        confirm(local, meta, info, allowed)
        proof["identity_confirmed"] = True
        return meta
    except (OSError, ValueError, RuntimeError) as exc:
        partial = (
            shot.reader.received_prefix()
            if shot and shot.reader and not delivered
            else b""
        )
        failure = dict(
            meta,
            recovery="isolated",
            trigger_requested=wire.get("requested", False),
            verified=False,
            bytes_received=len(partial),
        )
        raise error_type(
            f"IQW1 回读、归档或释放未确认，请核对板卡状态。{exc}",
            raw=partial,
            meta=failure,
        ) from exc


def verify_capture(raw, receipt, pairs, rate):
    crc = f"{zlib.crc32(raw):08x}"
    if (
        pairs != windows.SIZE // 2
        or rate != 20_000_000
        or len(raw) != windows.SIZE
        or receipt
        != {
            "bytes": windows.SIZE,
            "crc32": crc,
            "recomputed_crc32": crc,
            "signature": 1,
        }
        or type(receipt["signature"]) is not int
    ):
        raise ValueError("IQW1 无线快照回执不符")
    return {"board": "C5", "crc32": crc, "sha256": hashlib.sha256(raw).hexdigest()}


def matches(run, n, segment_id, meta, proof, *, released):
    try:
        snapshot = run["snapshot"]
        pre = snapshot["preflight"]
        plan = snapshot["plan"]
        wire = proof["wire"]
        transfer = wire["transfer"]
        binding = _binding(meta, proof, meta["crc32"])
        if not (
            n == proof["round"] == wire["round_no"] == plan["capture"]["rounds"] == 1
            and plan["source"] == "listen"
            and plan["control_path"] == plan["data_path"] == "wireless"
            and plan["silence"] == "window"
            and plan["sync"]["method"] == "free"
            and plan["sync"]["required"] == "none"
            and not plan["sync"]["leader"]
            and plan["capture"]["mode"] == "snapshot"
            and plan["capture"]["interval"] == "after_drain"
            and plan["capture"]["interval_us"] == 0
            and not plan["tx_slots"]
            and len(plan["rx"]) == 1
            and plan["rx"][0]["profile"] == PROFILE
            and plan["bridge"]
            == snapshot["bridge_device_id"]
            != plan["rx"][0]["device"]
            and snapshot["device_version"] >= 1
            and snapshot["bridge_device_version"] >= 1
            and pre["readout"] == meta["readout"] == "iqw1"
            and pre["experimental"] is meta["experimental"] is True
            and pre["board"] == "C5"
            and pre["profile"] == PROFILE
            and pre["center_hz"] == plan["center_hz"] == CENTER
            and pre["sample_count"] == windows.SIZE // 2
            and pre["sample_rate_hz"] == 20_000_000
            and pre["order_verified"]
            is pre["silence_verified"]
            is meta["silence_verified"]
            is False
            and pre["application"] == meta["original_application"] == "csi"
            and pre["boot_id"] == meta["original_boot_id"] != binding.boot
            and pre["physical_id"]
            == binding.device
            != pre["bridge_mac"]
            == meta["bridge_mac"]
            and pre["bridge_boot_id"] == meta["bridge_boot_id"]
            and re.fullmatch("[a-f0-9]{16}", pre["bridge_boot_id"])
            and re.fullmatch("[a-f0-9]{12}", pre["bridge_mac"])
            and all(pre[k] == meta[k] == v for k, v in ELFS.items())
            and meta["switch"] == "confirmed"
            and meta["trigger_requested"] is meta["verified"] is True
            and proof["run_id"] == run["run_id"]
            and proof["item_id"] == run["item_id"]
            and proof["segment_id"] == meta["segment_id"] == segment_id
            and proof["tag"]
            == meta["segment_tag"]
            == transfer["segment_tag"]
            == binding.tag.hex()
            and proof["sha256"] == meta["sha256"]
            and wire["run_id"] == run["run_id"].replace("-", "")
            and wire["requested"]
            is wire["accepted"]
            is wire["readback_verified"]
            is True
            and wire["status_before"] == wire["status_after"] == meta["receipt"]
            and proof["released"] is released
            and proof["identity_confirmed"] is released
            and wire.get("release_requested", False) is released
            and wire.get("release_ack", False) is released
            and "blocks" not in transfer
            and "capture_failed" not in wire
        ):
            return False
        if released:
            elapsed = wire["snapshot_to_release_ms"]
            if not (
                math.isfinite(elapsed)
                and transfer["duration_ms"] <= elapsed < READ_SECONDS * 1000
            ):
                return False
        windows.audit_windows(
            binding,
            dict(transfer, blocks=[]),
            limit_ms=READ_SECONDS * 1000,
            retry_noend=True,
        )
        return True
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return False


def verified_run(run, n, segment_id, meta):
    try:
        recovery = run["recovery"]
        proofs = recovery["iqw1"]
        return (
            isinstance(proofs, list)
            and len(proofs) == 1
            and "iqb1" not in recovery
            and recovery["recovery"] == "confirmed"
            and recovery["switch"] == "confirmed"
            and recovery["trigger_requested"] is True
            and re.fullmatch("[a-f0-9]{16}", recovery["restored_boot_id"]) is not None
            and recovery["restored_boot_id"]
            not in (meta["boot_id"], meta["original_boot_id"])
            and matches(run, n, segment_id, meta, proofs[0], released=True)
        )
    except (KeyError, TypeError):
        return False
