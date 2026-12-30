"""Wired rescue of one failed CH11 remote snapshot, never a replacement trial.

Use a direct, enrolled C5 B after the radio lease expires. Default: validate
offline. Use --preflight and then --read TICKET --out NEW. To permit one
IHFREE SAVED, both calls must explicitly include --release-saved before any
full UART drain. A missing WSTAT, uncertain WFREE or prior drain permits
copying only. A complete UART transfer sets DRAINED even without a release.
No acquisition, radio, discard, reboot, slot change or writes to the source.
"""

import argparse
import hashlib
import json
import re
import zlib
from contextlib import closing
from pathlib import Path
from time import monotonic

from csi_lab.board_info import SERIALS
from csi_lab.hardware.iq_air_window import PAYLOAD, SIZE
from csi_lab.hardware.iq_anchor import PAIRS, RATE, Endpoint, check_window
from csi_lab.hardware.iq_blocks import BlockAssembler, EndReceipt, Segment
from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.hardware.iq_wired import reserve_input_buffer
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Enrollment, LocalModes, speed
from csi_lab.signal.iq_receipt import parse_receipt, verify_capture

from . import iq_dual_build, iq_remote_manifest, iq_remote_report, iq_retained_read
from .iq_air_report import _equal, _need, _read, _transition_check
from .iq_anchor import fingerprint, scoped_ticket
from .iq_remote import ERRORS, _checkpoint
from .iq_retained import _exchange, _mode
from .iq_wired import _private

SCOPE = "c5-remote-wired-rescue/1"
STAGES = {
    "snapshot",
    "status_before",
    "windows",
    "integrity",
    "storage",
    "status_after",
    "before_release",
    "release",
}


def _journal(root, original, *, release_saved):
    """Only a failed, still pinned request is eligible. Inspect all checkpoints."""
    board = iq_remote_report._validate_plan(original)
    stage = original["stage"]
    _need(
        stage in STAGES
        and original["requested"] is True
        and original["success"] is original["restored"] is original["released"] is False
        and original["recovery_deferred"] is True
        and original["error"] in ("INTERRUPTED", stage.upper() + "_UNCONFIRMED")
        and not {
            "recovery",
            "after",
            "release_ack",
            "idle_after_release",
            "snapshot_to_release_ms",
        }.intersection(original)
        and not (root / "after-release.json").exists()
        and (
            "release_requested" not in original
            if stage != "release"
            else original["release_requested"] is True
        )
        and (
            "accepted" not in original
            if stage == "snapshot"
            else original["accepted"] is True
        )
    )
    obs = _transition_check(
        {"switch": {board["mac"]: original["switch"]}},
        board,
        original["before"],
        "switch",
        "iq",
    )
    prepared = iq_remote_report._prior(
        root,
        original,
        "before-snapshot.json",
        "before_snapshot",
        {
            "requested",
            "accepted",
            "transfer",
            "unverified_prefix_bytes",
            "status_before",
            "capture",
            "status_after",
            "release_requested",
            "error",
            "elapsed_s",
            "capture_failed",
        },
        storage_confirmed=False,
        readback_verified=False,
    )
    reservation = iq_remote_report._prior(
        root,
        prepared,
        "reservation.json",
        "reservation",
        {"switch", "recovery_deferred"},
    )
    _need(
        set(reservation)
        == {
            "scope",
            "run_id",
            "round_no",
            "stage",
            "success",
            "restored",
            "released",
            "storage_confirmed",
            "readback_verified",
            "plan",
            "before",
            "bridge_before",
            "guard_epoch_sha256",
        }
    )
    held = root / "before-release.json"
    if held.exists() or stage == "release":
        _need(stage in ("release", "before_release"))
        iq_remote_report._prior(
            root,
            original,
            held.name,
            "before_release",
            {"release_requested", "error", "elapsed_s"},
        )
    if release_saved:
        _need(
            original.get("accepted") is True
            and "status_before" in original
            and "capture_failed" not in original
            and "release_requested" not in original
            and not held.exists()
            and not held.is_symlink()
            and stage not in ("release", "before_release")
        )
    return ModeInfo(**obs)


def _wireless(root, trial):
    """Return only bytes actually persisted by the failed attempt."""
    partial, complete = root / "wireless.partial", root / "wireless.iq8"
    _need(not any(p.is_symlink() for p in (partial, complete)))
    _need(not (partial.exists() and complete.exists()))
    if partial.exists() or complete.exists():
        path = partial if partial.exists() else complete
        _need(
            path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size <= SIZE
        )
        raw = path.read_bytes()
        _need(len(raw) <= SIZE)
    else:
        raw = b""
    if "unverified_prefix_bytes" in trial or partial.exists():
        _need(partial.exists() and 0 < len(raw) <= SIZE)
        _equal(trial["unverified_prefix_bytes"], len(raw))
    if trial["storage_confirmed"] is True:
        _need(complete.exists() and len(raw) == SIZE)
        _equal(
            trial["capture"],
            {
                "file": complete.name,
                "bytes": SIZE,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "crc32": trial["status_before"]["crc32"],
                "sample_count": PAIRS,
                "rate_hz": RATE,
                "channel": 11,
                "board": "C5",
                "signature": 1,
            },
        )
    else:
        _need(trial["storage_confirmed"] is False and "capture" not in trial)
    if trial["stage"] in ("snapshot", "status_before"):
        _need(not raw and "status_before" not in trial and "transfer" not in trial)
    else:
        status = trial["status_before"]
        crc = status["crc32"]
        _need(re.fullmatch("[0-9a-f]{8}", crc))
        _equal(
            status,
            {"bytes": SIZE, "crc32": crc, "recomputed_crc32": crc, "signature": 1},
        )
        transfer = trial["transfer"]
        _equal(transfer["total_blocks"], (SIZE + PAYLOAD - 1) // PAYLOAD)
        _equal(transfer["payload_bytes"], PAYLOAD)
        if trial["stage"] not in ("windows", "integrity"):
            _equal(transfer["confirmed_bytes"], SIZE)
    return raw


def source(local, root, leaf_report, epoch, *, release_saved=False):
    """Reopen only the public image report and fixed original artifacts."""
    root = Path(root)
    _need(epoch.strip() and root.is_dir() and not root.is_symlink())
    trial = _read(root / "result.json")
    _need(trial["guard_epoch_sha256"] == fingerprint(epoch))
    info = _journal(root, trial, release_saved=release_saved)
    board = local.boards[info.mac]
    manifest = _read(Path(leaf_report))
    _need(
        SERIALS.get(board.serial) == 1
        and board.model == "C5"
        and not board.bridge
        and board.mac == info.mac
        and board.iq_elf == info.running_elf
        and board.csi_elf == info.other_elf
        and fingerprint(manifest) == trial["plan"]["leaf_manifest"]
        and manifest["target"] == "c5"
        and manifest["radio_app"] == "iq"
        and manifest["mode_group"] == manifest["radio_group"]
        and re.fullmatch("[0-9a-f]{32}", manifest["mode_group"])
        and manifest["partition_sha256"] == iq_dual_build.TABLE_SHA256
        and all(
            manifest[k] is True
            for k in ("remote_snapshot", "mode_bench", "retained_bench", "air_window")
        )
        and not {"sync_bench", "blocks_bench", "stream_bench"}.intersection(manifest)
        and manifest["iram_drain"]
        is manifest["priority_plan"]
        is manifest["trace_plan"]
        is True
        and manifest["anchor_ninth_pairs"] == 8640
        and tuple(manifest["anchor_tail"]) == iq_dual_build.PRIORITY_TAIL
        and all(manifest[k]["offset"] == iq_dual_build.SLOTS[k] for k in ("iq", "csi"))
        and manifest["iq"]["elf_sha256"] == board.iq_elf
        and manifest["csi"]["elf_sha256"] == board.csi_elf
        and set(manifest["iq"]["commands"]) == set(iq_remote_manifest._markers("iq"))
    )
    prior = _wireless(root, trial)
    if release_saved and trial["stage"] in ("windows", "integrity"):
        _equal(trial["transfer"]["confirmed_bytes"], len(prior))
    binding = fingerprint(
        [str(root.resolve(strict=True)), trial, hashlib.sha256(prior).hexdigest()]
    )
    return board, info, trial, prior, binding


def _snapshot(receiver, trial, binding, check):
    info = receiver.identity
    check()
    _mode(receiver, idle=False)
    check()
    diagnostic = _exchange(receiver, "IDIAG")
    # The initial remote overlay retains the wired bench's INFO-only guard
    # while held. Never synthesize a receipt from the public image markers.
    if diagnostic == "ERR IH BUSY":
        check()
        key = f"{info.boot} {trial['round_no']}"
        held = _exchange(receiver, f"IHOLD {key}")
        match = re.fullmatch(
            rf"@IHOLD 1 {key} (?:PARTIAL|DRAINED) {SIZE} ([0-9a-f]{{8}}) \1 [01]",
            held,
        )
        _need(match and held.endswith("1" if "DRAINED" in held else "0"))
        crc = match[1]
        diagnostic = None
    else:
        check_window(diagnostic, PAIRS, "C5")
        crc = parse_receipt(diagnostic, PAIRS, RATE)["crc32"]
    if trial["stage"] not in ("snapshot", "status_before"):
        _equal(
            trial["status_before"],
            {
                "bytes": SIZE,
                "crc32": crc,
                "recomputed_crc32": crc,
                "signature": 1,
            },
        )
        air = Segment(
            trial["guard_epoch_sha256"],
            trial["run_id"],
            str(trial["round_no"]),
            fingerprint(trial["plan"]),
            crc,
            info.mac,
            info.boot,
            1,
            SIZE,
            PAYLOAD,
        )
        _need(trial["transfer"]["segment_tag"] == air.tag.hex())
    else:
        _need("status_before" not in trial and "transfer" not in trial)
    if trial["stage"] in ("release", "before_release"):
        _need(trial["readback_verified"] is True)
        _equal(trial["status_after"], trial["status_before"])
    else:
        _need(trial["readback_verified"] is False and "status_after" not in trial)
    segment = Segment(
        binding,
        trial["run_id"],
        str(trial["round_no"]),
        fingerprint(trial["plan"]),
        crc,
        info.mac,
        info.boot,
        1,
        SIZE,
        4096,
    )
    proof = iq_retained_read._probe(receiver, segment, check)
    if diagnostic is None:
        _need(proof["state"] == held.split()[4])
    return segment, {**proof, "receipt": diagnostic}


def _copy(receiver, segment, trial, prior, before, out, check, recheck, release):
    assembler = BlockAssembler(segment)
    end = EndReceipt(segment.tag, SIZE, int(segment.segment, 16))
    indices = []
    report = {
        "scope": SCOPE,
        "stage": "read",
        "before": before,
        "source_sha256": segment.session,
        "run_id": segment.run,
        "round_no": trial["round_no"],
        "original_success": False,
        "released": False,
        "storage_confirmed": False,
        "release_authorized": release,
        "indices": indices,
    }

    def request(offsets):
        (offset,) = offsets
        indices.append(offset // segment.payload)
        yield iq_retained_read._frame(receiver, segment, offset, check)

    out.mkdir(mode=0o700, exist_ok=False)
    try:
        _checkpoint(out / "reservation.json", report)
        assembler.pull(request, window=1, retries=2)
        report["stage"] = "verify"
        raw = assembler.verified(end)
        if before["receipt"] is not None:
            verify_capture(raw, before["receipt"], PAIRS, RATE)
        _need(len(raw) == SIZE and f"{zlib.crc32(raw):08x}" == segment.segment)
        _need(segment.count == 88 and set(indices) == set(range(88)))
        report["stage"] = "save"
        path = out / "retained.iq8"
        saved = assembler.save(path, end)
        _need(saved.sha256 == hashlib.sha256(raw).hexdigest())
        report.update(
            storage_confirmed=True,
            blocks=segment.count,
            retries=len(indices) - segment.count,
            bytes=len(raw),
            file=path.name,
            sha256=saved.sha256,
            crc32=segment.segment,
            diagnostic_available=before["receipt"] is not None,
            wireless_status_bound="status_before" in trial,
            wireless_prefix_bytes=len(prior),
            wireless_prefix_matches=raw.startswith(prior),
        )
        report["stage"] = "after"
        same, after = _snapshot(receiver, trial, segment.session, check)
        _need(same == segment)
        _equal(after, {**before, "state": "DRAINED"})
        report["after"] = after
        recheck()
        if release:
            report["stage"] = "before_release"
            _need(report["wireless_prefix_matches"] and before["state"] == "PARTIAL")
            _checkpoint(out / "before-release.json", report)
            # Recheck the exact same held instance, immutable source and file
            # after the last persistence operation and before the only mutation.
            _equal(
                iq_retained_read._probe(receiver, segment, check),
                {k: v for k, v in after.items() if k != "receipt"},
            )
            recheck()
            _need(
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_nlink == 1
                and path.stat().st_size == SIZE
                and path.read_bytes() == raw
            )
            check()
            report["stage"] = "release"
            report["release_requested"] = True
            key = f"{segment.boot} {segment.round_id} {segment.segment}"
            _need(
                _exchange(receiver, f"IHFREE {key} SAVED")
                == f"@IHFREE 1 {key} RELEASED"
            )
            report["release_ack"] = True
            report["stage"] = "idle"
            _mode(receiver, idle=True)
            report["released"] = True
        report["stage"] = "done"
    except (*ERRORS, KeyboardInterrupt):
        report["error"] = report["stage"].upper() + "_UNCONFIRMED"
        if not report["storage_confirmed"] and assembler.confirmed:
            _private(out / "retained.partial", assembler.received_prefix())
            report["unverified_prefix_bytes"] = assembler.confirmed
    finally:
        _checkpoint(out / "result.json", report)
    return report


def rescue(
    local, root, leaf_report, epoch, *, ticket=None, dest=None, release_saved=False
):
    """Probe or read. A previously drained UART cannot grant a fresh release."""
    _need((ticket is None) == (dest is None) and type(release_saved) is bool)
    if dest is not None:
        dest = Path(dest)
        _need(
            not dest.exists()
            and not dest.is_symlink()
            and not dest.resolve().is_relative_to(Path(root).resolve(strict=True))
        )
    args = (local, root, leaf_report, epoch)
    board, info, trial, prior, binding = source(*args, release_saved=release_saved)
    with (
        PortGuard(epoch),
        local.lock,
        closing(local.open(local.resolve(board), speed("C5", "iq"))) as wire,
    ):
        wire.timeout, wire.write_timeout = 0.1, 0.5
        reserve_input_buffer(wire)
        receiver = Endpoint(wire, info, "C5")
        until = monotonic() + 30

        def check():
            if monotonic() >= until:
                raise PermissionError("保全时限已到")

        def recheck():
            _need(source(*args, release_saved=release_saved)[-1] == binding)
            check()

        segment, before = _snapshot(receiver, trial, binding, check)
        _need(not release_saved or before["state"] == "PARTIAL")
        recheck()
        expected = scoped_ticket(epoch, [SCOPE, board.serial, release_saved, before])
        if ticket is None:
            return expected
        _need(ticket == expected)
        return _copy(
            receiver, segment, trial, prior, before, dest, check, recheck, release_saved
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--leaf-report", type=Path, required=True)
    parser.add_argument("--epoch", required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--preflight", action="store_true")
    group.add_argument("--read", metavar="TICKET")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--release-saved", action="store_true")
    args = parser.parse_args(argv)
    if (args.read is None) != (args.out is None):
        parser.error("仅 --read 需要全新 --out 目录")
    try:
        local = LocalModes(
            Enrollment.model_validate_json(args.bindings.read_bytes()).devices
        )
        params = (local, args.trial, args.leaf_report, args.epoch)
        if args.read is None and not args.preflight:
            source(*params, release_saved=args.release_saved)
            print(json.dumps({"scope": SCOPE, "offline": True}))
        else:
            result = rescue(
                *params,
                ticket=args.read,
                dest=args.out,
                release_saved=args.release_saved,
            )
            if args.preflight:
                print(result)
            else:
                print(
                    json.dumps(
                        {
                            k: result[k]
                            for k in (
                                "stage",
                                "storage_confirmed",
                                "released",
                                "bytes",
                                "retries",
                                "wireless_prefix_matches",
                            )
                            if k in result
                        }
                    )
                )
                return int(result["stage"] != "done")
    except ERRORS:
        parser.error(
            "保全未确认。请保持供电，核对原轮次、B 镜像、缓存和授权，勿重复释放。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
