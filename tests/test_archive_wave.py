"""Verify replay counts, packet ordering and the heatmap wire layout."""

import json

import pytest

from csi_lab import plots
from csi_lab.frames import Frame, pack
from csi_lab.http import Problem


def frames(n):
    return [
        Frame(i, i, i * 10000, 0, None, 0, 11, 0, 0, -40, -90, bytes([3, 4]) * 53)
        for i in range(n)
    ]


def wave(data, replay=True, **params):
    session = {
        "devices": {
            "tx": {"firmware_id": 2, "port": "Tx"},
            **{role: {"port": role, "path": "usb"} for role in data},
        },
        "config": {
            "length": 106,
            "phy": "OFDM",
            "channel": 11,
            "period_us": 10000,
            "mode_id": 0,
            "ltf": "auto",
        },
    }
    q = {"axis": ["packet"], **{k: [v] for k, v in params.items()}}
    lanes = {
        role: (rows, rows[0] if rows else None, 0, False) for role, rows in data.items()
    }
    meta, pixels = plots.draw(session, lanes, q, replay).body.split(b"\n", 1)
    return json.loads(meta), pixels


def test_full_archive_exceeds_live_buffer(monkeypatch):
    rows = frames(5001)
    events = [
        {"window_no": i + 1 if i < 5000 else None, "source_index": {"A": i}}
        for i in range(len(rows))
    ]
    pkg = {
        "items": [{"item_id": "item", "role": "A"}],
        "run_id": "run",
        "status": "accepted",
    }
    monkeypatch.setattr(plots.packages, "package_info", lambda *_: pkg)
    monkeypatch.setattr(plots, "find", lambda *_: {"session_id": "s"})
    monkeypatch.setattr(plots.control, "detail", lambda *_: {})
    monkeypatch.setattr(plots.packages, "index_for", lambda *_: {"events": events})
    blocks = [
        {
            "source_index": i,
            "record_count": len(rows[i : i + 256]),
            "raw": pack(rows[i : i + 256]),
        }
        for i in range(0, len(rows), 256)
    ]
    monkeypatch.setattr(plots.packages, "chunks", lambda *_: blocks)
    monkeypatch.setattr(plots, "load", lambda _, block: block["raw"])
    _, data = plots.archived(None, None, "package", None)
    meta, pixels = wave({"A": data["A"][0]}, window="all")
    assert meta["rows"] == 5000
    assert len(pixels) == 2 * 5000 * 53
    displayed = meta["receivers"][0]["packetRows"]
    assert (displayed[0][0], displayed[-1][0]) == (4999, 0)
    _, partial = plots.archived(None, None, "package", 7)
    assert partial["A"][0] == rows[:7]


@pytest.mark.parametrize(
    "mode,width", [("polar", 53), ("iq", 53), ("cir", 64), ("pdp", 0)]
)
def test_archive_window_uses_paired_rows(mode, width):
    rows = frames(322)
    lanes = {"A": rows, "B": rows[1:-1]}
    for limit, n in [("all", 320), ("50", 50), ("500", 320)]:
        meta, pixels = wave(lanes, window=limit, mode=mode, spatial="1")
        assert len(pixels) == 4 * n * width
        assert meta["packetPairs"] == meta["rows"] == n
        assert meta["spatial"]["seq"] == list(range(321 - n, 321))
        for lane in meta["receivers"]:
            if mode == "pdp":
                assert lane["count"] == n
            else:
                assert [row[0] for row in lane["packetRows"]] == list(
                    range(320, 320 - n, -1)
                )


def test_archive_small_windows_and_live_compatibility():
    rows = frames(3)
    for opts in (
        {"replay": False, "window": "all"},
        {"axis": "time", "window": "all"},
        {},
    ):
        meta, pixels = wave({"A": rows}, **opts)
        assert meta["rows"] == 200 and len(pixels) == 2 * 200 * 53
    one, _ = wave({"A": rows[:1]}, window="all")
    assert one["rows"] == 1
    unpaired, _ = wave({"A": rows, "B": rows[:1]}, window="all", paired="0")
    assert unpaired["rows"] == 3 and unpaired["packetPairs"] == 1
    assert [len(r["packetRows"]) for r in unpaired["receivers"]] == [3, 1]
    disjoint, _ = wave({"A": rows, "B": rows[:1]}, window="2", paired="0", spatial="1")
    assert disjoint["packetPairs"] == 0 and disjoint["spatial"] is None
    for bad in ("0", "-20", "invalid"):
        with pytest.raises(Problem):
            wave({"A": rows}, window=bad)
