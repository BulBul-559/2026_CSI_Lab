"""Offline mixed C5/S31 same-frame report without shifting samples.

Use ROUND_DIRECTORY --write NEW.html. Requires its decoder-dual-ltf exchange,
original captures and the matching sibling ROUND_DIRECTORY.h5. Trusted local
files only. No decoder, radio, live Hub or network connection required.
"""

import argparse
import json
import re
from pathlib import Path

from csi_lab.hardware.iq_anchor import PAIRS, RATE
from csi_lab.signal.iq_events import LABELS

from .iq_anchor import fingerprint
from .iq_consensus import diagnose
from .iq_events import _require
from .iq_he import _read
from .iq_marker_diagnostic import marker_scores, segment_levels
from .iq_pair_h5 import _package, _verify
from .iq_pair_view import _line, _power
from .iq_wired import _private

_TEMPLATE = Path(__file__).with_suffix(".html")
_PER_US = RATE // 1_000_000


def _view(manifest, parts, proof, *, consensus=False):
    _require(
        manifest["same_event_verified"] is True
        and manifest["verification"]["evidence_source"] == "independent_decode",
        "SAME_EVENT_NOT_VERIFIED",
    )
    alignment = manifest["alignment"]
    by_model = {meta["model"]: (raw, meta) for raw, meta in parts}
    _require(
        len(parts) == len(by_model) == 2 and set(by_model) == {"C5", "S31"},
        "MIXED_PAIR_REQUIRED",
    )
    # The table always shows S31 minus C5. The diagnostic search, however,
    # must use the same reference and peer as the original decision.
    raw, meta = zip(by_model["C5"], by_model["S31"], strict=True)
    ids = [m["item_id"] for m in meta]
    _require(
        len(set(ids)) == 2
        and set(ids) == {alignment["reference"], alignment["peer"]}
        and all(len(r) == 2 * PAIRS for r in raw)
        and all(m["rate_hz"] == RATE and m["first_sample"] == 0 for m in meta),
        "INVALID_PAIR",
    )
    a = ids.index(alignment["reference"])
    b = 1 - a
    power = [_power(r) for r in raw]
    events = [
        e for e in manifest["events"][str(manifest["round_no"])] if e["event_id"] != "R"
    ]
    expected = [
        k for k, t in zip(LABELS, manifest["plan"]["schedule_us"], strict=True) if t
    ]
    _require(
        [e["event_id"] for e in events] == expected
        and "D1" in expected
        and all(set(e["received"]) == set(ids) for e in events),
        "INCOMPLETE_FRAME_SET",
    )
    frames = []
    for event in events:
        label = event["event_id"]
        # A failed relative fit can return before checking V. Require the
        # complete decoded frame to agree even for those unreached markers.
        _require(
            len(
                {
                    proof["receivers"][mac]["decoded"][label]["mpdu_sha256"]
                    for mac in ids
                }
            )
            == 1,
            "FRAME_IDENTITY_MISMATCH",
        )
        pair = [event["received"][mac] for mac in ids]
        pos = [f["first"] for f in pair]
        ends = [f["end"] for f in pair]
        length = ends[0] - pos[0]
        _require(length == ends[1] - pos[1], "FRAME_LENGTH_MISMATCH")
        scores = marker_scores(
            raw[a], raw[b], meta[a]["order"], meta[b]["order"], pos[a], pos[b], length
        )
        # One identical index range on the two native axes. Never centre each
        # trace on its own mark, and never resample or pad a truncated window.
        lo = max(0, min(pos) - 16 * _PER_US)
        hi = min(PAIRS, max(ends) + 16 * _PER_US)
        frames.append(
            {
                "id": label,
                "first": pos,
                "end": ends,
                "delta": (pos[1] - pos[0]) / _PER_US,
                "range": [lo / _PER_US, hi / _PER_US],
                "lines": [_line(p, lo, hi, _PER_US, _PER_US) for p in power],
                "scores": scores,
                **(
                    {
                        "levels": [
                            segment_levels(r, start, length)
                            for r, start in zip(raw, pos, strict=True)
                        ]
                    }
                    if consensus
                    else {}
                ),
                "checked": label in alignment["matches"],
            }
        )
    view = {
        "samplesPerUs": _PER_US,
        "n": PAIRS,
        "centerMHz": manifest["plan"]["center_hz"] / 1_000_000,
        "reference": meta[a]["model"],
        "fit": manifest["relative_fit_supported"],
        "frames": frames,
        "overview": [_line(p, 0, PAIRS, 128, _PER_US) for p in power],
    }
    if consensus:
        view["consensus"] = diagnose(
            manifest["plan"],
            proof,
            dict(zip(ids, raw, strict=True)),
            {m["item_id"]: m["order"] for m in meta},
        )
    return view


def render(directory, write, *, consensus=False):
    folder, destination = Path(directory), Path(write)
    _require(destination.suffix.lower() == ".html", "HTML_DESTINATION_REQUIRED")
    if destination.exists():
        raise FileExistsError("OUTPUT_EXISTS")
    _require(folder.is_dir() and not folder.is_symlink(), "TRUSTED_ROUND_REQUIRED")
    folder = folder.resolve(strict=True)
    package = folder.with_name(folder.name + ".h5")
    _require(
        not package.is_symlink()
        and package.is_file()
        and package.stat().st_size <= 8 * 1024 * 1024,
        "MATCHING_LOCAL_H5_REQUIRED",
    )
    exchange = folder / "decoder-dual-ltf"
    manifest, parts = _package(folder, exchange)
    _require(
        _read(exchange / "request.json").get("detector") == "dual_ltf",
        "DUAL_LTF_REQUIRED",
    )
    _verify(package, manifest, parts)
    proof = _read(exchange / "audit.json")
    _require(
        fingerprint(proof) == manifest["verification"]["audit_sha256"], "AUDIT_CHANGED"
    )
    view = _view(manifest, parts, proof, consensus=consensus)
    data = json.dumps(view, allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    template = _TEMPLATE.read_text(encoding="utf-8")
    _require(template.count("%%%DATA%%%") == 1, "BAD_TEMPLATE")
    _private(destination, template.replace("%%%DATA%%%", data).encode("utf-8"))
    return {
        "frames": len(view["frames"]),
        "readback_verified": True,
        "same_event_verified": True,
        "relative_fit_supported": view["fit"],
        **(
            {"diagnostic_candidate_supported": view["consensus"]["candidate_supported"]}
            if consensus
            else {}
        ),
        "sample_sync_verified": False,
        "absolute_time_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--write", type=Path, required=True)
    parser.add_argument(
        "--consensus",
        action="store_true",
        help="Also show a five-segment diagnostic fit, without reassessing acceptance.",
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
