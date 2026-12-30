"""Offline verification of a C5 remote passive run, with no serial or network access.

Check the retained payload against the two board-side CRC observations. There is
no second copy from the leaf UART. This is not evidence of silence, sample order,
the identity of an RF signal or synchronization. Never release a held segment.
"""

import argparse
import hashlib
import json
import math
import re
import zlib
from pathlib import Path

from csi_lab.hardware import iq_air_window as window
from csi_lab.hardware.iq_blocks import Segment

from . import iq_remote as remote
from .iq_air_report import _board, _equal, _need, _read, _transition_check, _windows
from .iq_anchor import fingerprint
from .iq_anchor_report import INVALID


def _prior(folder, report, name, stage, absent, **changes):
    prior = _read(folder / name)
    expected = {k: v for k, v in report.items() if k not in absent}
    expected.update(stage=stage, **changes)
    _equal(prior, expected)
    return prior


def _timing(seconds, limit):
    _need(
        type(seconds) in (int, float) and math.isfinite(seconds) and 0 < seconds < limit
    )


def _validate_plan(r):
    plan = r["plan"]
    for name in ("leaf", "via"):
        _need(re.fullmatch("[a-f0-9]{12}", plan[name]))
    for name in ("bridge_manifest", "leaf_manifest"):
        _need(re.fullmatch("[a-f0-9]{64}", plan[name]))
    _need(
        plan["leaf"] != plan["via"]
        and r["scope"] == plan["scope"] == remote.SCOPE
        and re.fullmatch("[a-f0-9]{64}", r["guard_epoch_sha256"])
        and re.fullmatch("[a-f0-9]{32}", r["run_id"])
        and type(r["round_no"]) is int
        and 0 < r["round_no"] < 2**31
        and r["before"]["mac"] == plan["leaf"]
        and r["bridge_before"]["mac"] == plan["via"]
        and plan["order_verified"] is False
        and plan["silence_verified"] is False
        and plan["sample_sync_verified"] is False
    )
    _equal(
        [
            plan[k]
            for k in (
                "channel",
                "center_hz",
                "rate_hz",
                "sample_count",
                "read_deadline_s",
                "lease_s",
            )
        ],
        [11, 2462000000, 20_000_000, 179456, 50, 60],
    )
    _board(plan["via"], r["bridge_before"])
    return _board(plan["leaf"], r["before"])


def _payload(folder, r, obs):
    path = folder / "wireless.iq8"
    _need(
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_nlink == 1
        and path.stat().st_size == window.SIZE
        and not (folder / "wireless.partial").exists()
        and r["storage_confirmed"] is True
        and r["readback_verified"] is True
    )
    raw = path.read_bytes()
    _need(len(raw) == window.SIZE)
    crc = f"{zlib.crc32(raw):08x}"
    sha = hashlib.sha256(raw).hexdigest()
    _equal(
        r["status_before"],
        {"bytes": window.SIZE, "crc32": crc, "recomputed_crc32": crc, "signature": 1},
    )
    _equal(r["status_before"], r["status_after"])
    _equal(
        r["capture"],
        {
            "file": path.name,
            "bytes": window.SIZE,
            "crc32": crc,
            "sha256": sha,
            "sample_count": 179456,
            "rate_hz": 20_000_000,
            "channel": 11,
            "board": "C5",
            "signature": 1,
        },
    )
    segment = Segment(
        session=r["guard_epoch_sha256"],
        run=r["run_id"],
        round_id=str(r["round_no"]),
        item=fingerprint(r["plan"]),
        segment=crc,
        device=obs["mac"],
        boot=obs["boot"],
        generation=1,
        size=window.SIZE,
        payload=window.PAYLOAD,
    )
    transfer = r["transfer"]
    _need(transfer["segment_tag"] == segment.tag.hex() and "blocks" not in transfer)
    stats = _windows(
        segment, dict(transfer, blocks=[]), remote_read_seconds=remote.READ_SECONDS
    )
    _timing(r["snapshot_to_release_ms"], remote.READ_SECONDS * 1000)
    _timing(r["elapsed_s"], 125)
    _need(
        stats["duration_ms"]
        <= r["snapshot_to_release_ms"]
        <= r["elapsed_s"] * 1000 + 0.001
    )
    return {"transfer": stats, "crc32": crc, "sha256": sha}


def inspect(directory):
    folder = Path(directory)
    row = {"passed": False, "silence_verified": False, "sample_sync_verified": False}
    step = "RESULT"
    try:
        r = _read(folder / "result.json")
        _need(
            r["success"] is True
            and r["restored"] is True
            and r["stage"] == "done"
            and r["recovery_deferred"] is False
            and not set(r).intersection(
                ("error", "capture_failed", "unverified_prefix_bytes")
            )
        )
        step = "ROUTE"
        leaf = _validate_plan(r)
        _equal(r["bridge_after"], r["bridge_before"])
        step = "SWITCH"
        obs = _transition_check(
            {"switch": {leaf["mac"]: r["switch"]}}, leaf, r["before"], "switch", "iq"
        )
        _need(r["requested"] is True and r["accepted"] is True)
        step = "PAYLOAD"
        measurements = _payload(folder, r, obs)
        step = "RELEASE"
        _need(
            r["release_requested"] is True
            and r["release_ack"] is True
            and r["released"] is True
        )
        _equal(r["idle_after_release"], obs)
        step = "RESTORE"
        returned = _transition_check(
            {"recovery": {leaf["mac"]: r["recovery"]}}, leaf, obs, "recovery", "csi"
        )
        _equal(returned, r["after"])
        _need(
            returned["boot"] != r["before"]["boot"]
            and returned["last_op"] != obs["last_op"]
        )
        step = "JOURNAL"
        idle = _prior(
            folder,
            r,
            "after-release.json",
            "idle",
            {"recovery", "after", "bridge_after", "elapsed_s"},
            success=False,
            restored=False,
            recovery_deferred=True,
        )
        saved = _prior(
            folder,
            idle,
            "before-release.json",
            "before_release",
            {
                "release_requested",
                "release_ack",
                "idle_after_release",
                "snapshot_to_release_ms",
            },
            released=False,
        )
        armed = _prior(
            folder,
            saved,
            "before-snapshot.json",
            "before_snapshot",
            {
                "requested",
                "accepted",
                "status_before",
                "transfer",
                "capture",
                "status_after",
            },
            storage_confirmed=False,
            readback_verified=False,
        )
        _prior(
            folder,
            armed,
            "reservation.json",
            "reservation",
            {"switch", "recovery_deferred"},
        )
        row.update(
            passed=True,
            restored=True,
            released=True,
            snapshot_to_release_ms=r["snapshot_to_release_ms"],
            elapsed_s=r["elapsed_s"],
            **measurements,
        )
    except INVALID:
        row["error"] = step
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directories", nargs="+", type=Path)
    rows = [inspect(folder) for folder in parser.parse_args(argv).directories]
    print(json.dumps({"results": rows}, allow_nan=False, indent=2))
    return int(any(not row["passed"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
