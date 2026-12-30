"""Offline S31 IQB1 trial → iq-h5/1. Without --write or --verify use memory only.

A verified segment survives a failed CSI recovery. Keep both results in the H5,
without promoting a bench capture to an accepted sample or opening a device.
"""

import argparse
import io
import json
import math
from pathlib import Path

from csi_lab.hardware.iq_uart_blocks import CENTER, RATE
from csi_lab.iq_capture_blocks import check_bench
from csi_lab.signal.iq import snapshot_quality
from csi_lab.signal.iq_h5 import read_capture, write_capture
from csi_lab.signal.iq_receipt import parse_receipt, verify_capture


def _record(trial, filename):
    with (trial / filename).open("rb") as handle:
        data = handle.read(65537)
    if len(data) > 65536:
        raise ValueError("IQB1 台架回执过大")
    report = json.loads(data)
    if not isinstance(report, dict):
        raise TypeError("IQB1 台架回执格式错误")
    return report


def _source(trial):
    result = _record(trial, "result.json")
    before = _record(trial, "before-recovery.json")
    if any(
        k not in before or before[k] != result.get(k)
        for k in ("plan", "before", "switch", "capture")
    ):
        raise ValueError("回程前后采样证据不一致")
    plan, entry, cap = result["plan"], result["switch"], result["capture"]
    device = entry["observed"]
    check_bench(plan, cap)
    pairs = plan["sample_count"]
    if (
        type(result["success"]) is not bool
        or result["success"] is not result["restored"]
        or result["sync"] != "unknown"
        or result["order_verified"] is not False
        or result["silence_verified"] is not False
        or entry["status"] != "confirmed"
        or device["running"] != "iq"
        or device["state"] != "valid"
        or cap["mac"] != device["mac"]
        or cap["iq_elf"] != device["running_elf"]
        or plan["csi_elf"] != device["other_elf"]
        or cap["boot"] != device["boot"]
        or cap["file"] != "capture.iq8"
    ):
        raise ValueError("IQB1 档位或切换身份不符")
    with (trial / "capture.iq8").open("rb") as handle:
        raw = handle.read(2 * pairs + 1)
    verified = verify_capture(raw, cap["receipt"], pairs, RATE)
    if verified["board"] != "S31" or any(
        cap[k] != verified[k] for k in ("sha256", "crc32")
    ):
        raise ValueError("IQB1 板端回执与主机摘要不一致")
    return raw, {
        "source": "s31-iqb1-bench",
        "package_id": cap["session"],
        "item_id": cap["mac"],
        "round_id": "1",
        "segment_id": cap["tag"],
        "board": "S31",
        "profile": plan["profile"],
        "order_verified": False,
        "silence_verified": False,
        "sync": "unknown",
        "review_status": "unreviewed",
        "wire": result,
        "quality": snapshot_quality(raw, RATE, plan["order"]),
        "order": plan["order"],
        "rate_hz": RATE,
        "center_hz": CENTER,
        "sample_count": pairs,
        "sha256": verified["sha256"],
        "crc32": verified["crc32"],
    }


def archive(
    trial: Path, *, write: Path | None = None, verify: Path | None = None
) -> dict:
    """Recompute source checks, then verify H5 bytes, provenance and data quality."""
    if write is not None and verify is not None:
        raise ValueError("写入与复读不能同时指定")
    try:
        raw, meta = _source(trial)
    except (KeyError, TypeError) as exc:
        raise ValueError("IQB1 台架证据不完整") from exc
    target = verify or write or io.BytesIO()
    if verify is None:
        write_capture(
            target,
            raw,
            rate_hz=RATE,
            order=meta["order"],
            center_hz=CENTER,
            metadata=meta,
        )
    restored, actual = read_capture(target)
    if restored != raw or actual != {
        **meta,
        "first_sample": 0,
        "valid_range": [0, meta["sample_count"]],
        "gaps": [],
        "events": [],
        "reviews": [],
        "encoding": "int8-interleaved",
    }:
        raise ValueError("IQB1 H5 字节、来源、区间或质量复读不符")
    return {
        "h5_roundtrip": True,
        "bytes": len(restored),
        "sample_count": meta["sample_count"],
        "sha256": actual["sha256"],
        "crc32": actual["crc32"],
        "order": actual["order"],
        "order_verified": False,
        "trial_success": actual["wire"]["success"],
        "auto_restored": actual["wire"]["restored"],
        "trial_error": actual["wire"].get("error"),
        "quality": actual["quality"],
    }


def hub_report(path):
    """Audit every window in one exported station. Never pool selected successes."""
    from csi_lab.signal import iq_replay

    from .iq_report import _stats

    path = path.resolve(strict=True)
    digest = iq_replay.file_digest(path)
    manifest, parts = iq_replay.verified_local_package(path, expected_sha256=digest)
    pre = manifest.get("snapshot", {}).get("preflight", {})
    if pre.get("readout") != "iqb1" or not parts:
        raise ValueError("需要有线 S31 IQB1 站次导出文件")
    proofs = manifest["recovery"]["iqb1"]
    n = len(parts)
    if len({p["tag"] for p in proofs}) != n or len({p["boot"] for p in proofs}) != 1:
        raise ValueError("IQB1 段标识重复或接收端中途重启")
    timings = {"rx_us": [], "drain_ms": [], "segment_ms": []}
    totals = {"short_reads": 0, "crc_errors": 0, "retries": 0}
    repaired = []
    for i, ((_, segment), proof) in enumerate(zip(parts, proofs, strict=True), 1):
        rx = parse_receipt(proof["receipt"], pre["sample_count"], RATE)
        timings["rx_us"].append(rx["elapsed_us"])
        timings["drain_ms"].append(segment["board_receipt"]["host_drain_ms"])
        timings["segment_ms"].append(proof["elapsed_ms"])
        for key in totals:
            if type(proof[key]) is not int or proof[key] < 0:
                raise ValueError("分块计数无效")
            totals[key] += proof[key]
        indices = proof["retry_indices"]
        if (
            proof["retries"] != proof["short_reads"] + proof["crc_errors"]
            or proof["retries"] > 2 * proof["block_count"]
            or len(indices) != min(proof["retries"], 64)
            or any(
                type(k) is not int or not 0 <= k < proof["block_count"] for k in indices
            )
            or indices != sorted(indices)
            or any(indices.count(k) > 2 for k in set(indices))
        ):
            raise ValueError("分块补读证据不符")
        if indices:
            repaired.append(
                {"round": i, "retry_indices": indices, "retries": proof["retries"]}
            )
    if any(
        type(x) not in (int, float) or not math.isfinite(x) or x < 0
        for values in timings.values()
        for x in values
    ):
        raise ValueError("分块计时无效")
    return {
        "scope": "one_exported_run",
        "sha256": digest,
        "profile": pre["profile"],
        "state": manifest["state"],
        "recovery": manifest["recovery"]["recovery"],
        "rounds": n,
        "distinct_payloads": len({p["sha256"] for p in proofs}),
        "bytes": sum(p["confirmed_bytes"] for p in proofs),
        "blocks": sum(p["block_count"] for p in proofs),
        **totals,
        "repaired": repaired,
        "timing": {key: _stats(data, n) for key, data in timings.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "trial", type=Path, help="保存有 capture.iq8 和回执的本机 IQB1 实验目录"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--hub",
        action="store_true",
        help="将输入视为开发 Hub 站次 H5，离线核对所有轮次和补读耗时",
    )
    mode.add_argument("--write", type=Path, help="创建新的私有 H5，随后逐字节复读")
    mode.add_argument(
        "--verify", type=Path, help="拿已有 H5 与原始台架目录核对，不写文件"
    )
    args = parser.parse_args(argv)
    try:
        result = (
            hub_report(args.trial)
            if args.hub
            else archive(args.trial, write=args.write, verify=args.verify)
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
