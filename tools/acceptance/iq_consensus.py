"""Recheck a decoded IQ bench round and report a diagnostic five-segment fit.

Do not write or replace the decoder audit or acceptance result. Supply
--dual-ltf only for a separate decoder-dual-ltf handoff.
"""

import argparse
import json
import re
from pathlib import Path

from csi_lab.hardware.iq_anchor import RATE, receiver_models
from csi_lab.signal.iq_events import LABELS
from csi_lab.signal.iq_marker_consensus import assess_consensus

from .iq_events import _require
from .iq_he import _read
from .iq_pair_h5 import _source


def diagnose(plan, proof, samples, orders):
    """Use the original reference direction even when H5 sorts the items."""
    match = proof["alignment"]
    ids = (match["reference"], match["peer"])
    _require(
        proof["same_event_verified"] is True
        and len(set(ids)) == len(samples) == 2
        and set(ids) == set(samples) == set(plan["rx"])
        and plan["rate_hz"] == RATE,
        "SAME_EVENT_PAIR_REQUIRED",
    )
    models = dict(zip(plan["rx"], receiver_models(plan), strict=True))
    targets = tuple(
        k
        for k, t in zip(LABELS, plan["schedule_us"], strict=True)
        if t and k.startswith("D")
    )
    result = assess_consensus(
        {k: samples[k] for k in ids},
        {k: proof["receivers"][k]["decoded"] for k in ids},
        targets,
        orders=orders,
    )
    fit = result["fit"]
    return {
        "reference_model": models[ids[0]],
        "peer_model": models[ids[1]],
        "rate_hz": RATE,
        "same_event_verified": True,
        "relative_fit_supported": proof["relative_fit_supported"],
        "original_error": match.get("error"),
        "candidate_offset_us": fit["offset_samples"] * 1_000_000 / RATE
        if fit
        else None,
        **result,
    }


def inspect_round(directory, *, dual_ltf=False):
    folder = Path(directory)
    _require(folder.is_dir() and not folder.is_symlink(), "TRUSTED_ROUND_REQUIRED")
    folder = folder.resolve(strict=True)
    exchange = folder / ("decoder-dual-ltf" if dual_ltf else "decoder")
    result, proof, samples, orders = _source(folder, exchange)
    _require(
        _read(exchange / "request.json").get("detector")
        == ("dual_ltf" if dual_ltf else None),
        "DETECTOR_MISMATCH",
    )
    return diagnose(result["plan"], proof, samples, orders)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--dual-ltf", action="store_true")
    try:
        report = inspect_round(**vars(parser.parse_args(argv)))
        data = json.dumps(report, allow_nan=False)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        parser.error(
            str(exc)
            if re.fullmatch("[A-Z][A-Z0-9_]{1,64}", str(exc))
            else "INVALID_ROUND_OR_EXCHANGE"
        )
    print(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
