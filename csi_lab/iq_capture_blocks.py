"""Private, opt-in S31 IQB1 recording contract. Never select by capacity alone."""

import hashlib
import re

from .hardware import iq_uart_blocks as wire
from .hardware.iq_blocks import Saved, Segment
from .store import uid

# Paired ELF identities in the reviewed S31 IQB1 build, not .bin digests.
CSI_ELF = "f5477b8b4435e1a514db82e1817ea5df60a191bcfb5b8dba7912472f67571456"
IQ_ELF = "34be98c38336f9178ace9c55e824fad6377b50913705b3dae9081b973e1b13f4"
CORE_CSI_ELF = "037929d9f7c2ecc96d3df26916de07225a2f5b92c8c4a0a8e4a110b7376a5c25"
DUAL_IQ_ELF = "a5cda1faf451cdb4acb497270d46c4808d59e6529d479a7e9961486ee59a254b"


def reset_for(csi, iq, profile):
    """A reviewed image *pair* determines both allowed lengths and reset path."""
    if (csi, iq, profile) == (CSI_ELF, IQ_ELF, wire.PROFILE):
        return "uart_rts"
    if (csi, iq) == (CORE_CSI_ELF, DUAL_IQ_ELF) and profile in wire.PROFILES.values():
        return "software"
    return None


def validate(board, profile):
    if (
        not board
        or board.model != "S31"
        or board.mac != profile.physical_id
        or board.bridge
        or board.iq_elf != profile.iq_elf
        or board.iq_reset not in ("software", "uart_rts")
        or board.iq_reset != reset_for(board.csi_elf, board.iq_elf, profile.profile)
        or profile.center_hz != wire.CENTER
    ):
        raise ValueError(
            "IQB1 须核对 S31 双应用镜像、复位方式及 2462 MHz 档位。旧版仅支持 8257536 对"
        )
    if profile.order_verified or profile.silence_verified:
        raise ValueError("IQB1 试验尚未验证分量顺序或全程静默")


def bench_reset(plan):
    """Bind a bench length to the paired build markers and both ELF identities."""
    pairs = plan["sample_count"]
    count = wire.block_count(pairs)
    expected = reset_for(plan["csi_elf"], plan["iq_elf"], plan["profile"])
    if (
        not expected
        or plan.get("short_blocks", False) is not (expected == "software")
        or plan.get("s31_core_reset", False) is not (expected == "software")
        or plan["profile"] != wire.PROFILES[pairs]
        or plan["model"] != "S31"
        or plan.get("blocks_bench") is not True
        or plan.get("stream_bench")
        or plan.get("sync_bench")
        or plan["order"] not in ("QI", "IQ")
        or (plan["rate_hz"], plan["center_hz"]) != (wire.RATE, wire.CENTER)
        or (plan["block_size"], plan["block_count"]) != (wire.BLOCK, count)
    ):
        raise ValueError("IQB1 台架镜像、分块指令集或长度不符")
    return expected


def check_bench(plan, cap):
    """Validate the standalone bench binding, independent of the Hub journal."""
    reset = bench_reset(plan)
    if (
        cap["profile"] != plan["profile"]
        or cap["iq_elf"] != plan["iq_elf"]
        or cap["mac"] != plan["mac"]
        or cap["block_size"] != plan["block_size"]
        or cap["block_count"] != plan["block_count"]
        or cap["confirmed_bytes"] != 2 * plan["sample_count"]
        or cap["trigger_requested"] is not True
        or cap["verified"] is not True
        or cap["released"] is not True
        or cap["abandoned"] is not False
        or not re.fullmatch("[0-9a-f]{32}", cap["session"])
        or not re.fullmatch("[0-9a-f]{32}", cap["tag"])
        or not re.fullmatch("[0-9a-f]{16}", cap["boot"])
        # Early long bench receipts did not carry explicit release intent.
        or cap.get("release_requested", reset == "uart_rts") is not True
        or cap.get("identity_confirmed", reset == "uart_rts") is not True
    ):
        raise ValueError("IQB1 台架档位、身份或释放证据不符")
    if reset == "software" or "challenge" in cap:
        if not re.fullmatch("[0-9a-f]{8}", cap["challenge"]):
            raise ValueError("IQB1 台架挑战值无效")
        segment = Segment(
            cap["session"],
            "s31-bench",
            "1",
            plan["profile"],
            "snapshot",
            plan["mac"],
            cap["boot"],
            int(cap["challenge"], 16) + 1,
            2 * plan["sample_count"],
            wire.BLOCK,
        )
        if cap["tag"] != segment.tag.hex():
            raise ValueError("IQB1 台架段标识与本次挑战不符")


class BlockJournal:
    """One run's receipts. Only the archive owner acknowledges a committed segment."""

    def __init__(self, run_id, item_id, *, reserve=None):
        self.run_id = run_id
        self.item_id = item_id
        self.reserve = reserve
        self.receipts = []
        self.saved = None

    def begin(self, n):
        if n != len(self.receipts) + 1:
            raise ValueError("IQB1 轮次不连续")
        self.saved = None
        evidence = {
            "run_id": self.run_id,
            "item_id": self.item_id,
            "segment_id": uid(),
            "round": n,
        }
        self.receipts.append(evidence)
        return evidence

    def acknowledge(self, raw):
        self.saved = Saved(
            bytes.fromhex(self.receipts[-1]["tag"]), hashlib.sha256(raw).hexdigest()
        )

    def require_saved(self, reader, sha):
        if self.saved != Saved(reader.segment.tag, sha):
            raise ValueError("IQB1 尚未确认可信持久副本，未请求释放")
        self.saved = None


def matches(run, n, segment_id, meta, proof, *, released):
    """Verify the full binding on install and again from the committed run on replay."""
    try:
        pre = run["snapshot"]["preflight"]
        pairs = pre["sample_count"]
        if (
            not isinstance(proof, dict)
            or not re.fullmatch("[0-9a-f]{32}", proof["session"])
            or not re.fullmatch("[0-9a-f]{8}", proof["challenge"])
            or not reset_for(pre["csi_elf"], pre["iq_elf"], pre["profile"])
            or type(pairs) is not int
            or wire.PROFILES.get(pairs) != pre["profile"]
        ):
            return False
        binding = Segment(
            proof["session"],
            run["run_id"],
            str(n),
            run["item_id"],
            segment_id,
            pre["physical_id"],
            meta["boot_id"],
            int(proof["challenge"], 16) + 1,
            2 * pairs,
            wire.BLOCK,
        )
        return (
            pre["readout"] == meta["readout"] == "iqb1"
            and pre["experimental"] is meta["experimental"] is True
            and pre["board"] == "S31"
            and pre["profile"] == proof["profile"] == meta["profile"]
            and pre["iq_elf"] == proof["iq_elf"] == meta["iq_elf"]
            and pre["csi_elf"] == meta["csi_elf"]
            and pre["center_hz"] == wire.CENTER
            and meta["sample_count"] == pairs
            and pre["sample_rate_hz"] == wire.RATE
            and pre["order_verified"] is False
            and pre["silence_verified"] is False
            and meta["silence_verified"] is False
            and proof["run_id"] == binding.run
            and proof["item_id"] == binding.item
            and proof["round"] == n
            and proof["segment_id"] == meta["segment_id"] == segment_id
            and proof["mac"] == binding.device
            and proof["boot"] == binding.boot
            and proof["tag"] == meta["segment_tag"] == binding.tag.hex()
            and proof["verified"] is True
            and proof["trigger_requested"] is True
            and proof["abandoned"] is False
            and proof["confirmed_bytes"] == binding.size
            and proof["block_count"] == binding.count
            and proof["block_size"] == wire.BLOCK
            and proof["receipt"] == meta["receipt"]
            and proof["crc32"] == meta["crc32"]
            and proof["sha256"] == meta["sha256"]
            and (
                (
                    proof["released"] is True
                    and proof["identity_confirmed"] is True
                    and (
                        proof.get("release_requested", pre["iq_elf"] == IQ_ELF) is True
                    )
                )
                if released
                else proof["released"] is False and not proof.get("release_requested")
            )
        )
    except (KeyError, TypeError, ValueError):
        return False
