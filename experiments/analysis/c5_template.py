"""Rebuild one C5 pair HE20 reference and evaluate other placements separately."""

import argparse
import csv
import json
from pathlib import Path

import numpy as np

from csi_lab.resources import S31_TEMPLATE

K = np.r_[-122:-1, 2:123]
CHANNELS = (1, 6, 11)


def rms(a):
    return np.sqrt(np.mean(np.square(a), axis=-1))


def remove_affine(a):
    # K is symmetric. Refit the median so compensation cannot add a time shift.
    return a - a.mean(axis=-1, keepdims=True) - (a @ K / (K @ K))[..., None] * K


def curve(filename, tx, ch):
    with np.load(filename, allow_pickle=False) as d:
        cfg = json.loads(str(d["cfg"]))
        if (
            (int(d["tx"]), int(d["rx"]), int(d["ch"])) != (tx, 1 - tx, ch)
            or cfg["channel"] != ch
            or cfg["phy"] != "HE SU"
            or cfg["mode_id"] != 4
            or cfg["fmt"] != 4
            or cfg["ltf"] != "auto"
            or cfg["bandwidth_hz"] != 20000000
            or cfg["length"] != 490
            or cfg["center_hz"] != (2407 + 5 * ch) * 1000000
        ):
            raise ValueError(f"Unexpected link or radio in {filename}")
        qi = d["qi"][20:220, K + 122, :]
        if (
            qi.shape != (200, 242, 2)
            or qi.dtype != np.int8
            or len(np.unique(d["seq"][20:220])) != 200
        ):
            raise ValueError(f"Need 200 distinct frames after warmup in {filename}")
        h = qi[..., 1] + 1j * qi[..., 0]
        if np.any(h == 0) or np.any((qi == -128) | (qi == 127)):
            raise ValueError(f"Missing tone or extreme I/Q value in {filename}")
        residual = np.rad2deg(remove_affine(np.unwrap(np.angle(h), axis=-1)))
        return (
            remove_affine(np.median(residual, axis=0)),
            residual,
            float(np.median(d["rssi"][20:220])),
            str(d["session"]),
            len(d["seq"]),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root", type=Path, help="Directory containing near07, near12-15 and near25"
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New directory for the generated files",
    )
    args = parser.parse_args()
    baseline = np.loadtxt(
        S31_TEMPLATE, delimiter=",", skiprows=1
    )
    if not np.array_equal(K, baseline[:, 0]):
        raise ValueError("Unexpected subcarrier axis")
    old = baseline[:, 2]
    rows = []
    curves = [K, old]
    labels = ["k", "s31_deg"]
    for group in ("near07", "near12-15", "near25"):
        runs = {
            (tx, ch): curve(args.root / group / f"{tx}-{1 - tx}-ch{ch}.npz", tx, ch)
            for tx in (0, 1)
            for ch in CHANNELS
        }
        if group == "near07":
            # Only the first placement is used to fit. Each direction and channel has equal weight.
            t = remove_affine(np.median([a[0] for a in runs.values()], axis=0))
            curves.append(t)
            labels.append("c5_deg")
        for (tx, ch), (c, packets, rssi, sid, total) in runs.items():
            curves.append(c)
            labels.append(f"{group}_tx{tx}_ch{ch}")
            rows.append(
                [
                    group,
                    tx,
                    1 - tx,
                    ch,
                    sid,
                    total,
                    len(packets),
                    rssi,
                    rms(c),
                    rms(c - old),
                    rms(c - t),
                    np.median(rms(packets - t)),
                    rms(c - runs[1 - tx, ch][0]),
                ]
            )
    args.output.mkdir(parents=True, exist_ok=False)
    f = np.exp(-1j * np.deg2rad(t))
    np.savetxt(
        args.output / "he20_c5_pair.csv",
        np.c_[K, K / 128, t, f.real, f.imag],
        fmt="%.12g",
        delimiter=",",
        header="k,normalized,template_deg,factor_re,factor_im",
        comments="",
    )
    np.savetxt(
        args.output / "curves.csv",
        np.array(curves).T,
        fmt="%.12g",
        delimiter=",",
        header=",".join(labels),
        comments="",
    )
    with (args.output / "metrics.csv").open("w", newline="", encoding="utf8") as output:
        writer = csv.writer(output)
        writer.writerow(
            [
                "placement",
                "tx",
                "rx",
                "ch",
                "session",
                "received",
                "used",
                "rssi_dbm",
                "curve_before_deg",
                "curve_s31_deg",
                "curve_c5_deg",
                "packet_c5_median_deg",
                "direction_diff_deg",
            ]
        )
        writer.writerows(rows)


if __name__ == "__main__":
    main()
