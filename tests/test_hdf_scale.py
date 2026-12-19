"""Exercise real H5 writing, processing, event offsets and reading with synthetic acquisition."""

import json

import h5py
import numpy as np
import pytest

from csi_lab import analysis, hdf, matrix, reader
from csi_lab.frames import Frame
from csi_lab.store import encode


def group(name, n, txs, length, count):
    def point(code, i):
        return {"code": code, "location_id": code, "x": i, "y": 1, "z": 2}

    radio = {
        "channel": 6 if length == 490 else 1,
        "length": length,
        "ltf": "auto",
        "primary_hz": 2437000000 if length == 490 else 2412000000,
        "bandwidth_hz": 20000000,
    }
    radio["center_hz"] = radio["primary_hz"]
    g = {
        "config": radio,
        "tx": {t: point(t, j) for j, t in enumerate(txs)},
        "targets": {f"R{i}": point(f"R{i}", i) for i in range(n)},
    }
    sources = {}
    for i in reversed(range(n)):
        for j, t in enumerate(reversed(txs)):
            if i >= count:
                continue
            pk = f"{name}-{i}-{t}"
            sources[pk] = {
                "package_id": pk,
                "location_id": f"R{i}",
                "group_id": name,
                "station_id": pk,
                "tx_site_id": t,
                "status": "accepted",
                "review_id": pk,
                "target_count": 2 + j,
            }
    return g, sources


def bundle(store, g, c, spec):
    n = c["target_count"]
    cfg = g["config"]
    role = "B"
    # One invalid record precedes every retained sequence.
    val = int(c["location_id"][1:]) % 120 + 1
    column = int(c["tx_site_id"][1:])
    lane = [
        Frame(
            i,
            i,
            i + 1,
            0,
            None,
            0,
            6,
            0,
            int(i == 0),
            -26,
            None,
            bytes([column + i, val]) * (cfg["length"] // 2),
        )
        for i in range(n + 1)
    ]
    events = [
        {
            "seq": i,
            "tx_us": i + 1,
            "window_no": i,
            "source_index": {role: i},
            "status": "selected",
        }
        for i in range(1, n + 1)
    ]
    pkg = {
        "items": [
            {"item_id": "b", "placement": {"code": c["location_id"]}, "role": role}
        ]
    }
    manifest = {
        "session": {"config": encode(cfg)},
        "run": {
            "session_id": "demo",
            "arrival": encode({"tx": {"code": c["tx_site_id"]}}),
        },
    }
    index = {"events": events, "excluded": {role: [{"source_index": 0}]}}
    data = pkg, manifest, index, {role: lane}
    return (
        data,
        analysis.compute(data, analysis.Preview(roles=[role], **spec["recipe"])),
        {},
        [],
    )


@pytest.mark.parametrize(
    ("layout", "n", "count"),
    [("by_rx_tx", 100, 100), ("independent", 100, 100), ("by_rx_tx", 10000, 2)],
)
def test_matrix_roundtrip(layout, n, count, tmp_path, monkeypatch):
    a, choices = group("he", n, ["T3", "T1", "T2"], 490, count)
    b, other = group("ht", 2, ["T1", "T2"], 114, 2)
    choices.update(other)
    seq = n == 10000
    spec = matrix.Scope(
        scene_version_id="lab",
        name="demo",
        plan_version_ids=["v1"],
        roles=["B"],
        target_role="B",
        layout=layout,
        recipe={"strategy": "sequence" if seq else "manual", "packet": 1},
    ).model_dump()
    base = {
        "spec": spec,
        "scene": {},
        "groups": {"he": a, "ht": b},
        "stations": {p: {"required": True} for p in choices},
    }
    snap = matrix.build(base, choices, {p: (p, 1) for p in choices})
    snap["template_digest"] = None
    monkeypatch.setattr(hdf, "extract", bundle)
    path = tmp_path / "demo.h5"
    hdf.export(
        None,
        path,
        json.loads(encode(snap)),
        {
            "release_id": "test",
            "completeness": "partial" if seq else "complete",
            "note": "",
        },
        lambda _: None,
    )
    meta = reader.describe(path, True)
    assert meta["groups"]["ht"]["shape"][-1] == 56
    with h5py.File(path) as f:
        g = f["groups/he"]
        if seq:
            assert g["dataset/cfr"].shape == (10000, 3, 4, 242)
            assert not np.any(g["dataset/valid_mask"][2:])
            assert g["dataset/valid_mask"][0, 2, :].tolist() == [
                True,
                True,
                False,
                False,
            ]
        else:
            expected = np.arange(1, 101)[:, None] + 1j * np.array([4, 2, 3])[None, :]
            shape = (100, 3, 242) if layout == "by_rx_tx" else (300, 242)
            assert g["dataset/cfr"].shape == shape
            np.testing.assert_array_equal(
                g["dataset/cfr"][:].reshape(100, 3, 242),
                np.broadcast_to(expected[:, :, None], (100, 3, 242)),
            )
        r = reader.read_slice(
            path, meta, reader.Slice(group_id="he", signal="processed")
        )
        assert (
            r["provenance"]["contributors"][0] == 0
            and r["provenance"]["source_indices"][0] == 1
        )
        assert g["capture/events"][0]["source_index"] == 1
        np.testing.assert_array_equal(r["imag"], 4)
