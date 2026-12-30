"""Inspect shared legacy preamble timing, never packet identity or synchronization.

python -m tools.acceptance.iq_preamble DIRECTORY [--order IQ|QI|both]
python -m tools.acceptance.iq_preamble RX.iq8 --slots-us 2000 5000

Raw files have no verified trigger or identity. --slots-us gives the one or two
D offsets relative to the same nominal C5 origin as A=1000, V=3500, B=7000 us.
All reported indices are zero-based sample pairs. Positive offset_us is late.
An exit code of zero means a readable input, not a passing physical test.
"""

import argparse
import json
from pathlib import Path

from csi_lab.hardware.iq_anchor import _schedule
from csi_lab.signal.iq_events import LABELS, digest
from csi_lab.signal.iq_preamble import MAX_PAIRS, preamble_windows

from .iq_events import _read_rx, _schedule_check


def inspect_capture(path: Path, order="both", slots_us=None):
    result = {
        "evidence_source": "legacy_preamble_only",
        "trigger_verified": False,
        "same_event_verified": False,
        "sample_sync_verified": False,
        "absolute_time_verified": False,
        "relative_fit_supported": False,
        "receivers": {},
    }
    if path.is_file():
        if (
            slots_us is None
            or path.is_symlink()
            or path.suffix.lower() != ".iq8"
            or path.stat().st_size > 2 * MAX_PAIRS
        ):
            raise ValueError("单个 C5 原始文件需要 .iq8 和 --slots-us 指定业务时隙")
        events = {
            k: {"offset_us": t}
            for k, t in zip(LABELS, _schedule(slots_us), strict=True)
            if t
        }
        samples = {"unbound": path.read_bytes()}
    else:
        if slots_us is not None:
            raise ValueError("台架目录必须沿用原始计划")
        initial = json.loads((path / "reservation.json").read_bytes())
        report = json.loads((path / "result.json").read_bytes())
        if not all(initial[k] == report[k] for k in ("plan", "run_id", "before")):
            raise ValueError("台架预约与结果不符")
        events = _schedule_check(report)
        samples = {mac: _read_rx(report, path, mac) for mac in report["plan"]["rx"]}
        if (
            report["round"]["trigger_verified"] is not True
            or len(set(samples.values())) != 2
        ):
            raise ValueError("双路触发未确认或原始片段重复")
        result.update(
            run_id=report["run_id"],
            round_no=report["round"]["round_no"],
            trigger_verified=True,
            restored=report.get("restored") is True,
        )
    for mac, raw in samples.items():
        result["receivers"][mac] = {
            "sha256": digest(raw),
            **preamble_windows(raw, events, order),
        }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("path", type=Path)
    parser.add_argument("--order", choices=("IQ", "QI", "both"), default="both")
    parser.add_argument("--slots-us", type=int, nargs="+")
    args = parser.parse_args(argv)
    try:
        result = inspect_capture(args.path, args.order, args.slots_us)
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        OSError,
        AttributeError,
    ) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
