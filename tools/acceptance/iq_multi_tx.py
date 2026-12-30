"""T12 dual-C5 offline timing study. No board access or change to Hub data.

python -m tools.acceptance.iq_multi_tx --example > study.json
python -m tools.acceptance.iq_multi_tx study.json

The JSON input combines an IQ plan, the Hub's corresponding preview and a
timing budget per round. The example creates one disposable offline planner
fixture. Its bounds are invented for arithmetic checks only. Replace all
bounds before using the report to plan real measurements.

anchor_us: lower/upper time of a board's reference proxy relative to the
same physical reference. lead_us advances the local timer relative to D.
timer_ppm: symmetric bound on local timer rate error. sample_ppm: independent
S31 ADC rate error. takeover_us: interval from timer to sample zero. valid_range:
half-open original S31 sample indices. arrival_us and clear_us: preamble
interval and last possible RF end relative to submit, observed at S31.
callback_us: independent upper bound from submit to callback on that local
timer. clearance_us: additional required silence between transmitters.
poll_lag_us: optional simulated delays at each local dispatch opportunity.
All time quantities are microseconds, with local tick frequency nominally 1 MHz.

Exit 0 = fits stated assumptions only, 1 = conflict or miss, 2 = invalid
input. The output contains no grant, radio command or synchronization proof.
"""

import argparse
import json
from pathlib import Path

from csi_lab.hardware.iq_multi_tx import assess


def example():
    from .iq_sync import scenario

    plan, preview = scenario("C", rounds=2)

    def sender():
        return {
            "anchor_us": [0, 20],
            "lead_us": 10,
            "timer_ppm": 40,
            "arrival_us": [10, 40],
            "clear_us": 270,
            "callback_us": 300,
        }

    def timing(n):
        return {
            "round_no": n,
            "tx": {"C5-A": sender(), "C5-B": sender()},
            "rx": {
                "device": "S31",
                "anchor_us": [0, 10],
                "lead_us": 150,
                "timer_ppm": 30,
                "takeover_us": [50, 70],
                "sample_ppm": 40,
                "valid_range": [0, 179456],
            },
            "clearance_us": 100,
        }

    return {"plan": plan, "preview": preview, "rounds": [timing(1), timing(2)]}


def main(argv=None):
    cli = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--example", action="store_true", help="Show a synthetic, two-round input"
    )
    mode.add_argument("study", nargs="?", type=Path, help="Offline T12 input JSON")
    args = cli.parse_args(argv)
    if args.example:
        print(json.dumps(example(), indent=2))
        return 0
    try:
        data = json.loads(args.study.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or data.keys() != {"plan", "preview", "rounds"}:
            raise ValueError("需要 plan、preview 及 rounds 三项")
        result = assess(**data)
    except (OSError, ValueError, TypeError) as exc:
        cli.error(str(exc))
    print(json.dumps(result, indent=2))
    return int(not result["simulation_fits"])


if __name__ == "__main__":
    raise SystemExit(main())
