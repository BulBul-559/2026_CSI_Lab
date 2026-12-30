"""Render verified local dual-IQ bench rounds as one offline power comparison.

Pass trusted iq_anchor directories, each with its own decoder/ exchange and a
sibling <directory-name>.h5 from iq_pair_h5. No uploaded H5 or arbitrary file
paths. The page carries reduced power bins and relative timings only.
"""

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np

from csi_lab.hardware.iq_anchor import RATE
from csi_lab.signal.iq_events import LABELS

from .iq_events import _require
from .iq_pair_h5 import _package, _verify
from .iq_wired import _private

_TEMPLATE = Path(__file__).with_suffix(".html")
_PER_US = RATE / 1_000_000


def _power(raw):
    # A component swap leaves I² + Q² unchanged. Square only after widening.
    pairs = np.frombuffer(raw, dtype=np.int8).reshape(-1, 2).astype(np.float64)
    return (pairs * pairs).sum(axis=1) / 128**2


def _line(power, start, stop, step, units, *, origin=0, scale=1.0, bias=0.0):
    """Plot each whole bin at its own centre without resampling or padding."""
    _require(
        0 <= start < stop <= len(power) and stop - start >= step, "SHORT_BIN_RANGE"
    )
    end = start + (stop - start) // step * step
    means = power[start:end].reshape(-1, step).mean(axis=1)
    return {
        "start": ((start + step / 2 - bias) / scale - origin) / units,
        "step": step / scale / units,
        "db": np.round(10 * np.log10(np.maximum(1e-8, means)), 2).tolist(),
    }


def _detail(power, first, interval, scale, bias):
    # Both views use exactly the same visible reference-axis interval. Crop
    # before slicing, including at negative offsets, to prevent NumPy wrap.
    ref, peer = power
    lo = max(0, first - 320, interval[0], math.ceil(-bias / scale))
    hi = min(
        len(ref),
        len(peer),
        first + 960,
        interval[1],
        math.floor((len(peer) - bias) / scale),
    )
    _require(lo <= first < hi, "MARK_OUTSIDE_INTERSECTION")
    # peer_index = scale * reference_index + bias. Keep only complete
    # measured bins; express their midpoints on the inverse-mapped axis.
    start = max(0, math.ceil(scale * lo + bias))
    stop = min(len(peer), math.floor(scale * hi + bias))
    return {
        "range": [(lo - first) / _PER_US, (hi - first) / _PER_US],
        "lines": [
            _line(ref, lo, hi, 8, _PER_US, origin=first),
            _line(peer, lo, hi, 8, _PER_US, origin=first),
            _line(peer, start, stop, 8, _PER_US, origin=first, scale=scale, bias=bias),
        ],
    }


def _view(manifest, parts):
    alignment = manifest.get("alignment", {})
    fit = alignment.get("fit", {})
    _require(
        manifest.get("same_event_verified") is True
        and manifest.get("relative_fit_supported") is True
        and alignment.get("relative_fit_supported") is True
        and fit.get("verified") is True,
        "RELATIVE_FIT_NOT_VERIFIED",
    )
    # H5 items are sorted by MAC. The time axis follows the plan's reference,
    # which is not necessarily that sorted list's first item.
    ids = [alignment["reference"], alignment["peer"]]
    by_id = {meta["item_id"]: (raw, meta) for raw, meta in parts}
    _require(len(parts) == len(by_id) == 2 and set(by_id) == set(ids), "INVALID_PAIR")
    models = [by_id[mac][1]["model"] for mac in ids]
    _require(all(m in ("C5", "S31") for m in models), "INVALID_MODELS")
    power = [_power(by_id[mac][0]) for mac in ids]
    n = len(power[0])
    scale = fit["scale"]
    bias = fit["offset_samples"]
    interval = alignment["reference_common_interval"]
    _require(
        n == len(power[1])
        and scale > 0
        and math.isfinite(scale)
        and math.isfinite(bias)
        and 0 <= interval[0] < interval[1] <= n
        and interval[1] - interval[0] == alignment["common_samples"],
        "INVALID_FIT_INTERVAL",
    )
    marks = []
    for event in manifest["events"][str(manifest["round_no"])]:
        label = event["event_id"]
        if label == "R":
            continue
        _require(
            label in LABELS and set(event["received"]) == set(ids), "MISSING_EVENT"
        )
        pos = [event["received"][mac]["first"] for mac in ids]
        marks.append(
            {
                "id": label,
                "pos": pos,
                **_detail(power, pos[0], interval, scale, bias),
            }
        )
    _require(any(m["id"].startswith("D") for m in marks), "NO_TARGET")
    # No identifiers, raw samples, paths, credentials, frames or user labels.
    return {
        "round": manifest["round_no"],
        "models": models,
        "n": n,
        "samplesPerUs": _PER_US,
        "centerMHz": manifest["plan"]["center_hz"] / 1_000_000,
        "shift": bias,
        "scale": scale,
        "drift": fit["drift_ppm"],
        "residual": fit["validation_residual_samples"],
        "interval": interval,
        "common": alignment["common_samples"],
        "marks": marks,
        "overview": [_line(p, 0, n, 128, _PER_US * 1000) for p in power],
        "corr": min(alignment["matches"][k]["confidence"] for k in ("A", "B", "V")),
    }


def render(directories, write, dual_ltf=False):
    """Verify every source first; write a new file only if all rounds qualify."""
    destination = Path(write)
    _require(destination.suffix.lower() == ".html", "HTML_DESTINATION_REQUIRED")
    if destination.exists():
        raise FileExistsError("OUTPUT_EXISTS")
    rows, seen = [], set()
    for source in directories:
        folder = Path(source)
        _require(folder.is_dir() and not folder.is_symlink(), "TRUSTED_ROUND_REQUIRED")
        folder = folder.resolve(strict=True)
        package = folder.with_name(folder.name + ".h5")
        _require(
            not package.is_symlink()
            and package.is_file()
            and package.stat().st_size <= 8 * 1024 * 1024,
            "MATCHING_LOCAL_H5_REQUIRED",
        )
        manifest, parts = _package(
            folder, folder / ("decoder-dual-ltf" if dual_ltf else "decoder")
        )
        _require(manifest["run_id"] not in seen, "DUPLICATE_ROUND")
        seen.add(manifest["run_id"])
        # Recompute from local IQ8 and trusted decoder receipts. Use H5 only
        # to verify the same samples, metadata and fit, never to supply plots.
        _verify(package, manifest, parts)
        rows.append(_view(manifest, parts))
    _require(rows, "MISSING_ROUNDS")
    data = json.dumps(rows, allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    template = _TEMPLATE.read_text(encoding="utf-8")
    _require(template.count("%%%DATA%%%") == 1, "BAD_TEMPLATE")
    _private(destination, template.replace("%%%DATA%%%", data).encode("utf-8"))
    return {
        "rounds": len(rows),
        "relative_fit_verified": True,
        "absolute_time_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directories", nargs="+", type=Path)
    parser.add_argument("--write", type=Path, required=True)
    parser.add_argument(
        "--dual-ltf",
        action="store_true",
        help="Use the separate decoder-dual-ltf exchange",
    )
    try:
        result = render(**vars(parser.parse_args(argv)))
    except (
        ValueError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        parser.error(
            str(exc)
            if re.fullmatch("[A-Z][A-Z0-9_]{1,64}", str(exc))
            else "INVALID_ROUND_OR_H5"
        )
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
