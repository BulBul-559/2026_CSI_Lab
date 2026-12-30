"""One UART-only S31 diagnostic round trip. No radio, sampler or RTS reset."""

import argparse
import json
import re
from contextlib import closing
from pathlib import Path
from time import monotonic

from csi_lab.board_info import SERIALS
from csi_lab.hardware.iq_mode import ModeInfo, ModeTarget, ModeTransaction
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Binding, LocalModes, speed

from . import iq_install

RAM_REQUIRED = 2 * 8257536


def _check(test):
    if not test:
        raise ValueError("S31 复位试验身份、复位方式或 PSRAM 不符合预期")


def diagnostic(reply, mode):
    slot = mode.running
    header = f"@SRESET 1 {slot} {mode.boot} "
    match = re.fullmatch(
        header
        + r"([0-9]{1,3}) ([0-9]{1,9}) ([0-9]{1,9}) 1 CSI-LAB/S31/RESET/1/"
        + slot
        + r"\r?\n",
        reply.decode("ascii"),
    )
    _check(match and mode.idle and mode.state == "valid")
    cause, total, largest = map(int, match.groups())
    if slot == "iq":
        _check(cause == 3 and RAM_REQUIRED <= largest <= total)
    else:
        _check(slot == "csi" and total == 0 and largest == 0)
    return {
        "slot": slot,
        "boot": mode.boot,
        "reset_reason": cause,
        "psram_bytes": total,
        "largest_bytes": largest,
    }


def read_status(local, board, mode):
    with (
        local.lock,
        closing(local.open(local.resolve(board), speed("S31", mode.running))) as port,
    ):
        port.timeout = port.write_timeout = 1.0
        cmd = b"SRESET\n"
        _check(port.write(cmd) == len(cmd))
        return diagnostic(port.readline(200), mode)


def run(local, board, result, *, expected_boot=None, rounds=1, read=read_status):
    """Without a fresh preflight boot only issue read-only commands."""
    _check(
        board.model == "S31"
        and board.iq_reset == "software"
        and not board.bridge
        and SERIALS.get(board.serial) == 2
    )
    _check(type(rounds) is int and 1 <= rounds <= 3)
    mac = board.mac

    def probe():
        info = ModeInfo.parse(local.exchange(mac, b"MINFO\n", 2.0))
        _check(info.mac == mac and info.idle and info.state == "valid")
        return info

    result["stage"] = "initial"
    before = probe()
    _check(
        before.running == "csi"
        and before.running_elf == board.csi_elf
        and before.other_elf == board.iq_elf
    )
    result.update(
        initial=read(local, board, before), csi_elf=board.csi_elf, iq_elf=board.iq_elf
    )
    if not expected_boot:
        result.update(stage="preflight")
        return
    _check(expected_boot == before.boot)
    seen = {before.boot}
    trips = result["trips"] = []
    for i in range(rounds):
        start = monotonic()
        current = {}
        trips.append(current)
        tx = ModeTransaction(
            local,
            generation=i + 1,
            authorized=lambda start=start: monotonic() - start < 60,
            timeout_s=22,
        )
        target = ModeTarget(mac, before.boot, "iq", board.csi_elf, board.iq_elf)
        for slot in ("iq", "csi"):
            result["stage"] = "switch_" + slot
            t = monotonic()
            entry = (tx.switch([target]) if slot == "iq" else tx.restore())[mac]
            current[slot] = {
                "status": entry.status,
                "error": entry.error,
                "commit_ack": entry.commit_ack,
                "confirmation_ack": entry.confirmation_ack,
                "elapsed_ms": round((monotonic() - t) * 1000, 3),
            }
            _check(
                entry.status == "confirmed"
                and entry.original == before
                and entry.commit_ack
                and entry.confirmation_ack
            )
            after = probe()
            _check(
                after == entry.observed
                and after.boot not in seen
                and after.running == slot
            )
            seen.add(after.boot)
            result["stage"] = "probe_" + slot
            current[slot].update(read(local, board, after))
            before = after
    result.update(stage="done", success=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csi", type=Path)
    parser.add_argument("iq", type=Path)
    parser.add_argument("--binding", type=Path, required=True)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--execute-from-boot", default=None)
    parser.add_argument("--rounds", type=int, default=1, choices=[1, 2, 3])
    args = parser.parse_args()
    _check(
        args.epoch.strip()
        and (
            args.execute_from_boot is None
            or re.fullmatch("[a-f0-9]{16}", args.execute_from_boot)
        )
    )
    board = Binding.model_validate_json(args.binding.read_bytes())
    pair, _ = iq_install.load_pair(args.csi, args.iq)
    _check(
        pair.get("s31_reset_bench") is True
        and pair["target"] == "s31"
        and board.csi_elf == pair["csi"]["elf_sha256"]
        and board.iq_elf == pair["iq"]["elf_sha256"]
    )
    result = {"success": False, "stage": "lock"}
    with args.out.open("x", encoding="utf8") as out:
        try:
            with PortGuard(args.epoch):
                run(
                    LocalModes([board]),
                    board,
                    result,
                    expected_boot=args.execute_from_boot,
                    rounds=args.rounds,
                )
        finally:
            json.dump(result, out, indent=2)
            print(result["stage"], len(result.get("trips", [])))


if __name__ == "__main__":
    main()
