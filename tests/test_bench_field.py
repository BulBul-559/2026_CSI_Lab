"""Exercise the offline audit against non-trivial archive indices in a temporary Hub."""

from hashlib import sha256

import h5py
import pytest
from bench_field import run
from bench_workflow import publish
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

from web.tests.simulator import Boards

hub = hub_fixture


def test_offline_audit(hub, monkeypatch):
    def transmit(self, target):
        # Pair 1..100, leaving 0 and 102 unmatched and 101 paired but redundant.
        values = [[n, n * 10000, *self.packet[0][2:]] for n in range(103)]
        bad = values[0].copy()
        bad[7] = 1
        self.rows = [values[0], values[0], *values[1:102]]
        self.packet = [bad, *values[1:]]

    store = hub.app.state.store
    monkeypatch.setattr(Boards, "transmit", transmit)
    with simulate(store):
        ready(hub)
        root, scope = six(hub, points=1)
        path = save(hub, root, {**scope, "review": "visit"})
        q = checked(hub.get(path))
        token = begin(hub, path, q)
        state = wait_review(hub, path, token)
        confirmed = selection(hub, state["visits"][0], token)
        checked(post(hub, path + "/reviews", confirmed, state["version"]))
    scene = checked(hub.get(root.removesuffix("/queues")))["scene_version_id"]
    publish(hub, scene, q["plans"], 6)
    listing = run(store.root)
    rid = listing["releases"][0]["release_id"]
    args = store.root, q["queue_id"], rid
    with pytest.raises(ValueError, match="次数"):
        run(*args)
    with pytest.raises(ValueError, match="未找到"):
        run(store.root, "unrelated", rid)
    counts = run(*args, points=1)
    assert counts["simulated_links"] == 18 and counts["scope"] == "模拟板数据"
    assert counts["official_pairs"] == 600 and counts["extra_pairs"] == 6
    assert counts["unmatched"] == counts["excluded"] == 12
    assert counts["frames"] == 6 * 2 * 103

    # Even when a defective publisher recorded a matching SHA, the masks must
    # be verified independently against the physical source indices.
    path = store.root / "exports" / (rid + ".h5")
    with h5py.File(path, "r+") as f:
        pkg = next(iter(f["packages"].values()))
        lane = next(iter(pkg["items"].values()))
        lane["official_mask"][1] = False
    with pytest.raises(ValueError, match="摘要|长度"):
        run(*args, points=1)
    with store.transaction(True) as cx:
        cx.execute(
            "UPDATE release SET sha256=?,size_bytes=? WHERE release_id=?",
            (sha256(path.read_bytes()).hexdigest(), path.stat().st_size, rid),
        )
    with pytest.raises(ValueError, match="正式窗口"):
        run(*args, points=1)
