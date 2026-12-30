"""Single-board temporary observation on a dedicated enrolled bench.

Use only with the Hub and other owners disconnected. Preflight prints the boot
identifier for the explicit --observe request. No raw file or project is created.
"""

import argparse
import json
from contextlib import closing
from pathlib import Path
from threading import Event
from time import monotonic

from csi_lab.iq_capture import local_adapter
from csi_lab.iq_local import local_service
from csi_lab.iq_plans import PROFILES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preflight", action="store_true")
    action.add_argument("--observe", action="store_true")
    parser.add_argument("--enrollment", required=True, type=Path)
    parser.add_argument("--approvals", required=True, type=Path)
    parser.add_argument("--mac", required=True)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--center-hz", required=True, type=int)
    parser.add_argument("--expected-boot")
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.observe and not args.expected_boot:
        parser.error("请先用 --preflight 确认板卡，再将启动标识传入 --expected-boot")
    stop = Event()
    deadline = monotonic() + 600
    with closing(local_service(None, args.enrollment)) as modes:
        adapter = local_adapter(
            modes,
            args.approvals,
            authorized=lambda: args.observe and monotonic() < deadline,
            owns_lease=lambda: args.observe and not modes.stopping.is_set(),
        )
        profile = PROFILES[args.profile]
        device = {"physical_id": args.mac, "model": profile["model"]}
        check = adapter.preflight(device, profile, args.center_hz)
        print(json.dumps(check, ensure_ascii=False), flush=True)
        if args.preflight:
            return
        if args.expected_boot != check["boot_id"]:
            parser.error("预检以来启动标识已改变，请重新核对")
        with closing(adapter.batch(check, stop, args.rounds)) as batch:
            last = None
            for _, last in batch:
                print(json.dumps(last, ensure_ascii=False), flush=True)
            print(json.dumps({"recovery": last["recovery"]}), flush=True)


if __name__ == "__main__":
    main()
