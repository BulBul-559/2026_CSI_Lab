"""T01 historical IQ8 replay. Run python -m tools.acceptance.iq_samples from CSI_Lab.

No serial connection or service. The two display orders are assumptions, not
calibration. Nothing is written unless --export-dir is supplied.
"""

import argparse
import io
import json
from pathlib import Path

from csi_lab.signal.iq import preview
from csi_lab.signal.iq_h5 import read_capture, write_capture
from csi_lab.signal.iq_receipt import parse_receipt, verify_capture

DEMO = Path(__file__).resolve().parents[4] / "demo"
RATE = 20_000_000
C5_COUNT = 179456
C5_COMMAND = "IQ8CHAINLONG 179456 1797 8576 7424"
S31_COUNT = 8257536


def _headers(run: Path, command: str) -> list[str]:
    report = json.loads((run / "observations.json").read_text(encoding="utf-8"))
    if report["frequency_mhz"] != 5785:
        raise ValueError("C5 历史记录频率不匹配")
    return report["observations"][command]


def _check(name, raw, pairs, center_hz, receipt, sha256, evidence, export_dir):
    verified = verify_capture(raw, receipt, pairs, RATE)
    if verified["sha256"] != sha256:
        raise ValueError(f"{name} 历史样本 SHA-256 不符")
    result = preview(raw, RATE, "IQ")
    json.dumps(result, allow_nan=False)
    target = io.BytesIO()
    metadata = {
        "package_id": name,
        "source": "historical",
        "board": verified["board"],
        "order_verified": False,
        "receipt_evidence": evidence,
        "bs": [],
        "quality": result["quality"],
        "sync": "unknown",
        "review_status": "unreviewed",
    }
    write_capture(
        target, raw, rate_hz=RATE, center_hz=center_hz, order="IQ", metadata=metadata
    )
    restored, info = read_capture(target)
    if (
        restored != raw
        or info["sample_count"] != pairs
        or info["order_verified"]
        or info["center_hz"] != center_hz
        or info["quality"] != result["quality"]
    ):
        raise ValueError(f"{name} H5 回读核验失败")
    if export_dir:
        export_dir.mkdir(parents=True, exist_ok=True)
        with (export_dir / f"{name}.h5").open("xb") as output:
            output.write(target.getbuffer())
    return {
        "name": name,
        "bytes": len(restored),
        "samples": pairs,
        "duration_ms": result["duration_ms"],
        "crc32": verified["crc32"],
        "sha256": sha256,
        "order_verified": False,
        "h5_roundtrip": True,
        "quality": result["quality"],
    }


def verify_samples(demo=DEMO, export_dir=None):
    runs = demo / "espsoup_iq8/runs"
    bad = _headers(runs / "5785-video-recapture-20261204-175448", C5_COMMAND)
    failed = next(
        line for line in bad if "signature 0" in line and "status ESP_OK" in line
    )
    try:
        parse_receipt(failed, C5_COUNT, RATE)
    except ValueError:
        pass
    else:
        raise AssertionError("C5 失败签名被误判为成功")

    c5 = runs / "5785-iq8-89728-repeat-20261127-112931"
    receipt = _headers(c5, C5_COMMAND)[0]
    first = _check(
        "c5-1797",
        (c5 / "iq8-1.bin").read_bytes(),
        C5_COUNT,
        5785000000,
        receipt,
        "8cc3d080fd1fc071b0eeef49c065fba4c4e29a57ed4bfdda0da4a91963fbd0ab",
        receipt,
        export_dir,
    )
    old = runs / "5785-iq8-chain-plan-confirm"
    previous = _headers(old, "IQ8CHAINLONG 179456 773 8576 7424")[0]
    other = verify_capture((old / "iq8-1.bin").read_bytes(), previous, C5_COUNT, RATE)
    if other["crc32"] != "3a8f25b0":
        raise ValueError("C5 773 历史样本不符")

    s31 = demo / "s31_iq8_snapshot"
    lines = (
        (s31 / "s31-limit-verification.log").read_text(encoding="utf-8").splitlines()
    )
    if not lines[0].startswith(f"2462000000 Hz, {RATE} Sa/s,"):
        raise ValueError("S31 历史记录频率或采样率不符")
    second = _s31_sample(
        s31,
        lines,
        "s31",
        "longest-8257536.iq8",
        S31_COUNT,
        "25a45762523a00fa9eb768ae3b7d82079b8bd6f83aa68eb48ed6942727ae3c6c",
        export_dir,
    )
    short = _s31_sample(
        s31,
        lines,
        "s31-baseline",
        "baseline.iq8",
        179456,
        "87272446ca692578609f201b4d6facd0d56aa9a1110bfd145ded01de934482f7",
        export_dir,
    )
    return {
        "c5_invalid_signature_rejected": True,
        "c5_773_crc32": other["crc32"],
        "s31_timing_source": "rounded_verification_log",
        "captures": [first, second, short],
    }


def _s31_sample(s31, lines, name, filename, pairs, sha256, export_dir):
    evidence = next(
        line
        for line in lines
        if f"PASS pairs={pairs} " in line and line.endswith("uart_export=True")
    )
    fields = dict(token.split("=", 1) for token in evidence.split() if "=" in token)
    # The archived log retained expected time (0.1 us), not the original UART
    # clock counter. Only replay its timing check. Keep the actual log as evidence.
    estimated_clock_pairs = round(float(fields["expected_us"]) * RATE / 1e6)
    reconstructed = (
        f"DATA {fields['pairs']} {fields['crc']} {fields['nodes']} "
        f"{fields['backlog']} {fields['measured_us']} {estimated_clock_pairs}"
    )
    return _check(
        name,
        (s31 / "captures" / filename).read_bytes(),
        pairs,
        2462000000,
        reconstructed,
        sha256,
        evidence,
        export_dir,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", type=Path, default=DEMO)
    parser.add_argument("--export-dir", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            verify_samples(args.demo, args.export_dir), ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
