"""Opt-in Q01, real Hub/Agent with tagged simulated boards, through H5 download."""

import io
import json
import os
import time
from base64 import b64encode
from hashlib import sha256

import h5py
import numpy as np
from test_hub import headers
from test_joint import (
    begin,
    checked,
    hub_fixture,
    post,
    ready,
    save,
    selection,
    simulate,
    six,
    wait_review,
)

from csi_lab.store import uid
from web.tests.simulator import Boards

hub = hub_fixture


def tag(index, cfg):
    return (
        6 * index
        + 2 * (1, 6, 11).index(cfg["channel"])
        + (4, 1).index(cfg["mode_id"])
        + 1
    )


def mark(rows, value):
    for j, row in enumerate(rows):
        row[8] = b64encode(bytes([j, value % 256]) * (row[3] // 2)).decode()


def publish(hub, scene, plans, count, *, groups=6):
    spec = {
        "name": "Q01 标记帧",
        "scene_version_id": scene,
        "target_role": "B",
        "roles": ["A", "B"],
        "plan_version_ids": [p["active_plan_version_id"] for p in plans.values()],
        "layout": "by_rx_tx",
        "recipe": {"strategy": "sequence"},
    }
    path = "datasets/" + checked(post(hub, "datasets", spec))["dataset_id"]
    preview = checked(hub.post(path + "/selection-preview", json={"mode": "latest"}))
    selection = checked(
        hub.put(
            path + "/selection",
            json={"mode": "latest", "preview_hash": preview["preview_hash"]},
            headers=headers(uid(), 1),
        )
    )
    assert selection["covered"] == count and selection["missing_stations"] == 0
    valid = checked(hub.post(path + "/validate", json={}))
    release = checked(
        post(
            hub,
            path + "/releases",
            {"validation_hash": valid["validation_hash"], "completeness": "complete"},
            2,
        )
    )
    url = "releases/" + release["release_id"]
    until = time.monotonic() + 180
    while time.monotonic() < until:
        obj = checked(hub.get(url))
        if obj["state"] not in ("queued", "running"):
            break
        time.sleep(0.25)
    assert obj["state"] == "ready" and not obj["changed_reviews"], obj
    data = hub.get(url + "/file").content
    assert sha256(data).hexdigest() == obj["sha256"]
    view = checked(hub.post("views", json={"release_id": release["release_id"]}))
    assert len(view["groups"]) == groups
    print("H5", len(data), obj["sha256"], flush=True)
    return data


def verify(f, points, records):
    assert set(f["packages"]) == records.keys()
    assert len(f["groups"]) == 6
    tags, items, groups = set(), set(), set()
    for g in f["groups"].values():
        radio = json.loads(g["radio"][()])
        src = g["capture/sources"]
        cfr = g["dataset/cfr"]
        assert cfr.shape == (points, 1, 100, 2, len(g["frequency/subcarrier_indices"]))
        assert src.shape == (points, 1, 2)
        print(radio["channel"], radio["mode_id"], cfr.shape, flush=True)
        locations = set()
        for i in range(points):
            pair = [json.loads(src[i, 0, r]) for r in range(2)]
            pid = pair[0]["package_id"]
            assert pid not in groups
            groups.add(pid)
            ix, sid, loc, xyz = records[pid]
            locations.add(loc)
            value = tag(ix, radio)
            tags.add(value)
            for r, info in enumerate(pair):
                assert info["package_id"] == pid and info["station_id"] == sid
                assert info["role"] == "AB"[r] and info["location_id"] == loc
                item = info["item"]
                assert item["placement"]["xyz_m"] == (xyz if r else [1, 0, 1])
                assert item["item_id"] not in items
                items.add(item["item_id"])
                lane = f["packages"][pid]["items"][item["item_id"]]
                assert lane.attrs["role"] == "AB"[r]
                assert info["contributors"] == list(range(100))
                np.testing.assert_array_equal(lane["seq"][:], np.arange(100))
                np.testing.assert_array_equal(
                    lane["official_mask"][:], np.ones(100, bool)
                )
                target = np.broadcast_to(
                    (value if r else -value) + 1j * np.arange(100)[:, None],
                    (100, cfr.shape[-1]),
                )
                np.testing.assert_array_equal(lane["cfr_raw"][:], target)
                np.testing.assert_array_equal(cfr[i, 0, :, r, :], target)
        assert len(locations) == points
    assert groups == records.keys() and len(items) == 12 * points
    assert tags == set(range(1, 6 * points + 1))
    print(
        "Verified visits/packages/items/frames",
        points,
        len(groups),
        len(items),
        len(items) * 100,
        flush=True,
    )


def test_queue_to_h5(hub, monkeypatch):
    points = int(os.environ.get("CSI_Q01_POINTS", "17"))
    assert 1 <= points <= 17
    review = os.environ.get("CSI_Q01_REVIEW", "each")
    assert review in {"each", "visit"}
    original = Boards.configure

    def configure(self, p, observation):
        result = original(self, p, observation)
        self.signal_tag = tag(i, p["config"])
        mark(self.packet, self.signal_tag)
        return result

    def transmit(self, target):
        self.rows = [row.copy() for row in self.packet]
        mark(self.rows, -self.signal_tag)

    monkeypatch.setattr(Boards, "configure", configure)
    monkeypatch.setattr(Boards, "transmit", transmit)
    records = {}
    with simulate(hub.app.state.store):
        ready(hub)
        root, scope = six(hub, points=points)
        if review == "visit":
            scope["review"] = review
        path = save(hub, root, scope)
        scene = checked(hub.get(root.removesuffix("/queues")))["scene_version_id"]
        for i in range(points):
            q = checked(hub.get(path))
            assert q["scope"]["review"] == review
            v = q["visits"][i]
            assert q["next_visit_id"] == v["visit_id"]
            b = next(p for p in v["setup"]["points"] if p["role"] == "B")
            xyz = b["xyz_m"]
            token = begin(hub, path, q, xyz)
            for j in range(6 if review == "each" else 1):
                state = wait_review(hub, path, token)
                visit = state["visits"][i]
                lines = visit["lines"]
                assert len(lines) == 6 and state["accepted"] == len(records)
                pending = lines[j : j + 1] if review == "each" else lines
                assert state["pending"] == len(pending)
                if review == "each":
                    assert all(l["state"] == "accepted" for l in lines[:j])
                    assert not any(l["attempts"] for l in lines[j + 1 :])
                for line in pending:
                    assert line["state"] == "review" and line["attempts"] == 1
                    assert line["matched"] == 100 and line["package_id"] not in records
                    records[line["package_id"]] = (
                        i,
                        line["station_id"],
                        b["point_id"],
                        xyz,
                    )
                checked(
                    post(
                        hub,
                        path + "/reviews",
                        selection(hub, visit, token, xyz),
                        state["version"],
                    )
                )
                if review == "each" and j < 5:
                    checked(post(hub, path + "/lease", {"token": token}))
            print("Reviewed", review, i + 1, len(records), flush=True)
        q = checked(hub.get(path))
        assert q["state"] == "completed" and q["accepted"] == len(records) == points * 6
        assert len(checked(hub.get(path + "/attempts"))["items"]) == len(records)
        with hub.app.state.store.transaction() as cx:
            counts = dict(
                cx.execute(
                    "SELECT action,count(*) FROM audit WHERE entity_id=? GROUP BY action",
                    (q["queue_id"],),
                )
            )
            assert counts["queue.started"] == points
            assert counts["queue.reviewed"] == (
                points * 6 if review == "each" else points
            )
    data = publish(hub, scene, q["plans"], len(records))
    with h5py.File(io.BytesIO(data)) as f:
        verify(f, points, records)
