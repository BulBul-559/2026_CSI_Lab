"""Collect paired, untouched C5 CSI for the phase drift experiment (pause the live viewer first)."""
import json
from pathlib import Path
import time
import numpy as np

from experiments.legacy.radio import command, connect, key, options


def collect(args):
    args.out.mkdir(parents=True, exist_ok=False)
    with connect(args, (args.seconds + 3)*1000000//args.period) as (tx, receivers, initial):
        print([r.status for r in receivers], flush=True)
        command(tx, f"TX START {args.seconds}")
        time.sleep(args.seconds + .2)
        end = command(tx, "TX STOP")
        time.sleep(1.1)
    by_source = [{key(f): f for f in r.rows} for r in receivers]
    keys = sorted(by_source[0].keys() & by_source[1].keys(), key=lambda k: (k[0]-initial["accepted"]) % 2**32)
    n = len(keys)
    sent = end["accepted"]-initial["accepted"]
    report = dict(seconds=args.seconds, paired=n, sent=sent, before=initial, after=end, receivers=[])
    arrays = dict(seq=np.array([k[0] for k in keys], np.uint32), tx_us=np.array([k[1] for k in keys], np.uint32))
    for index, (r, source) in enumerate(zip(receivers, by_source), 1):
        matched = [source[k] for k in keys]
        for field, dtype in (("rx_us", np.uint32), ("invalid", bool), ("rssi", np.int8), ("drops", np.uint32)):
            arrays[f"{field}{index}"] = np.array([getattr(f, field) for f in matched], dtype=dtype)
        arrays[f"qi{index}"] = np.frombuffer(b"".join(f.tones for f in matched), np.int8).reshape(n,53,2)
        report["receivers"].append(dict(port=r.name, received=r.count, unique=len(source), crc=r.bad,
                                  status=r.status, error=r.error, drops=r.rows[-1].drops-r.rows[0].drops if r.rows else None,
                                  median_rssi=float(np.median(arrays[f"rssi{index}"])) if n else None))
    (args.out/"capture.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)
    if n == 0:
        raise RuntimeError("No matching probes")
    np.savez(args.out/"paired.npz", **arrays)


if __name__ == "__main__":
    parser = options()
    parser.add_argument("--seconds", type=int, default=30, choices=range(1, 121), metavar="S")
    parser.add_argument("--out", type=Path, required=True)
    collect(parser.parse_args())
