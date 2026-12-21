import json
import sqlite3
import zlib
from dataclasses import replace

import pytest

from csi_lab import frames, legacy
from csi_lab.store import Store, one


def sample(i, seq, stamp=None):
    return frames.Frame(
        i,
        seq,
        seq * 10 if stamp is None else stamp,
        3,
        None,
        4,
        11,
        0,
        0,
        -63,
        None,
        bytes(range(245)) * 2,
    )


def test_codec():
    data = [sample(0, 20), replace(sample(1, 21), noise_floor=-99, arrival_mono_us=0)]
    blob = frames.pack(data)
    assert len(blob) == 1064
    assert frames.unpack(blob) == data
    assert frames.Frame.from_wire(0, data[0].wire()) == data[0]
    for invalid in (
        blob[:-1],
        blob + b"!",
        b"",
        blob[:45] + b"x" + blob[46:],
        b"wrong" + blob[5:],
    ):
        with pytest.raises(ValueError):
            frames.unpack(invalid)


def match(lanes, goal=2):
    return frames.index_events(lanes, target=goal, channel=11, fmt=4, length=490)


def test_pairing():
    lanes = {
        r: [sample(i, v) for i, v in enumerate(values)]
        for r, values in {"A": [20, 21, 22, 22, 25], "B": [20, 22, 23, 25]}.items()
    }
    result = match(lanes)
    assert [e["status"] for e in result["events"]] == [
        "selected",
        "unmatched",
        "selected",
        "unmatched",
        "extra",
    ]
    assert result["events"][2]["source_index"] == {"A": 2, "B": 1}
    assert result["excluded"]["A"] == [{"source_index": 3, "reason": "duplicate"}]
    assert result["sequence_gaps"] == 1
    # 21 is present on A only. The missing union key 24 is outside the window.
    assert frames.window_continuity(result) == {
        "selected": 2,
        "first_seq": 20,
        "last_seq": 22,
        "missing": 1,
        "jumps": 1,
        "missing_only": {"A": 0, "B": 1},
        "missing_all": 0,
        "max_gap_us": 20,
    }
    lanes["B"][3] = replace(lanes["B"][3], invalid=1)
    assert match(lanes, 3)["matched"] == 2
    lanes["A"][1] = replace(lanes["A"][1], ch=6)
    assert match(lanes)["excluded"]["A"][0]["reason"] == "channel"
    assert match({"A": lanes["A"], "B": []})["matched"] == 0


def test_window_continuity():
    top = 2**32
    lanes = {
        r: [sample(i, seq % top, (seq * 10) % top) for i, seq in enumerate(values)]
        for r, values in {
            "A": [-3, -1, 2, 4, 10],
            "B": [-4, -3, -2, -1, 0, 2, 4, 10],
        }.items()
    }
    assert frames.window_continuity(match(lanes, 3)) == {
        "selected": 3,
        "first_seq": top - 3,
        "last_seq": 2,
        "missing": 3,
        "jumps": 2,
        "missing_only": {"A": 2, "B": 0},
        "missing_all": 1,
        "max_gap_us": 30,
    }
    assert frames.window_continuity(match({"A": lanes["A"]}))["missing_all"] == 1
    assert frames.window_continuity(match(lanes, 1)) is None
    assert frames.window_continuity(match({"A": [], "B": []})) is None
    continuous = match({"B": [sample(0, 1), sample(1, 2), sample(2, 10)]})
    assert continuous["sequence_gaps"] == 7
    assert frames.window_continuity(continuous)["missing"] == 0


def test_rollover():
    a = [sample(0, 0, 50), sample(1, 0xFFFFFFFF, 0xFFFFFFFE), sample(2, 1, 2300000000)]
    events = match({"A": a})["events"]
    assert [e["relative_us"] for e in events] == [0, 52, 2300000002]
    with pytest.raises(ValueError):
        match({"A": [sample(0, 7), sample(1, 7, 99)]})
    with pytest.raises(ValueError):
        match({"A": [sample(0, 7), sample(1, 8, 4)]})


def test_legacy(tmp_path):
    source = tmp_path / "old.sqlite"
    meta = {
        "n": 2,
        "task": 5,
        "radio": {
            "mode": 4,
            "force": 0,
            "ch": 11,
            "rx": [0, 1],
            "period": 10000,
            "src": 2,
        },
    }
    data = [{r: sample(i, i).wire() for r in ("0", "1")} for i in range(2)]
    with sqlite3.connect(source) as cx:
        cx.executescript("""CREATE TABLE identity(id,uid); INSERT INTO identity VALUES (1,'old');
            CREATE TABLE tasks(id,name,bs,created); INSERT INTO tasks VALUES (5,'t','[]','');
            CREATE TABLE points(id,status,meta,raw);""")
        cx.execute(
            "INSERT INTO points VALUES (4,'review',?,?)",
            (json.dumps(meta), zlib.compress(json.dumps(data).encode())),
        )
    store = Store(tmp_path / "new")
    store.start()
    try:
        assert not legacy.stage(store, source)["added"]
        assert legacy.stage(store, source, commit=True)["added"] == 1
        assert legacy.stage(store, source, commit=True)["existing"] == 1
        assert legacy.verify(store) == 1
        with sqlite3.connect(source) as cx:
            cx.execute("UPDATE points SET status='saved'")
        with pytest.raises(ValueError, match="同号"):
            legacy.stage(store, source, commit=True)
        with store.transaction() as cx:
            path = one(
                cx,
                "SELECT relative_path FROM asset WHERE media_type='application/x-csb1'",
            )
        (store.root / path["relative_path"]).write_bytes(b"bad")
        with pytest.raises(ValueError, match="摘要"):
            legacy.verify(store)
    finally:
        store.close()
