"""Exercise the offline audit against non-trivial archive indices in a temporary Hub."""

import time
from collections import Counter
from hashlib import sha256

import h5py
import pytest
from bench_field import run, window_stats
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

from csi_lab import coordinator, joint_lock
from web.tests.simulator import Boards

hub = hub_fixture


def test_window_gaps_ignore_extras_and_handle_rollover():
    top = 2**32
    # A misses 0, B misses -2, both miss 1. Ignore -4 and 3 outside the window.
    window = [(top - 3, top - 20), (top - 1, 0), (2, 30)]
    a = set(window) | {(top - 4, top - 30), (top - 2, top - 10)}
    b = set(window) | {(0, 10), (3, 40)}
    stats = Counter()
    window_stats(window, [a, b], stats)
    assert stats == {
        "contiguous_windows": 0,
        "window_missing_a_only": 1,
        "window_missing_b_only": 1,
        "window_missing_both": 1,
        "max_window_gap_us": 30,
    }
    window_stats([(0, 10), (1, 20)], [{(0, 10), (1, 20)}] * 2, stats)
    assert stats["contiguous_windows"] == 1 and stats["max_window_gap_us"] == 30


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
    assert counts["verified_links"] == 18
    assert counts["contiguous_windows"] == 6

    # Keep the archive untouched while changing one session's route.
    with store.transaction(True) as cx:
        sid, original = cx.execute(
            "SELECT session_id,path FROM session_device WHERE role='A' LIMIT 1"
        ).fetchone()
        update = "UPDATE session_device SET path=? WHERE session_id=? AND role='A'"
        cx.execute(update, ("air" if original == "usb" else "usb", sid))
    with pytest.raises(ValueError, match="会话设备绑定"):
        run(*args, points=1)
    with store.transaction(True) as cx:
        cx.execute(update, (original, sid))

    path = store.root / "exports" / (rid + ".h5")

    def refresh_digest():
        with store.transaction(True) as cx:
            cx.execute(
                "UPDATE release SET sha256=?,size_bytes=? WHERE release_id=?",
                (sha256(path.read_bytes()).hexdigest(), path.stat().st_size, rid),
            )

    # B has a measured arrival offset. Only the topology must stay on plan.
    for key, index, corrupt, error in (
        ("rx_positions_m", (0, 0), 2.1, "计划坐标"),
        ("tx_labels", 0, "T002", "拓扑标签"),
        ("round_no", 0, 2, "复测轮次"),
    ):
        with h5py.File(path, "r+") as f:
            axis = next(iter(f["groups"].values()))["topology"][key]
            original = axis[index]
            axis[index] = corrupt
        refresh_digest()
        with pytest.raises(ValueError, match=error):
            run(*args, points=1)
        with h5py.File(path, "r+") as f:
            next(iter(f["groups"].values()))["topology"][key][index] = original

    # Even when a defective publisher recorded a matching SHA, the masks must
    # be verified independently against the physical source indices.
    with h5py.File(path, "r+") as f:
        pkg = next(iter(f["packages"].values()))
        lane = next(iter(pkg["items"].values()))
        lane["official_mask"][1] = False
    with pytest.raises(ValueError, match="摘要|长度"):
        run(*args, points=1)
    refresh_digest()
    with pytest.raises(ValueError, match="正式窗口"):
        run(*args, points=1)


def test_rehearsal_checks_rejected_predecessor_without_relaxing_q01(hub):
    store = hub.app.state.store
    with simulate(store):
        ready(hub)
        root, scope = six(hub, points=1)
        path = save(hub, root, {**scope, "review": "visit"})
        q = checked(hub.get(path))
        token = begin(hub, path, q)
        state = wait_review(hub, path, token)
        body = selection(hub, state["visits"][0], token)
        old = body["selected"][-1]
        old.update(decision="rejected", reason="序号不全")
        checked(post(hub, path + "/reviews", body, state["version"]))
        token = begin(hub, path, checked(hub.get(path)))
        state = wait_review(hub, path, token)
        newer = selection(hub, state["visits"][0], token)
        assert len(newer["selected"]) == 1
        checked(post(hub, path + "/reviews", newer, state["version"]))
    scene = checked(hub.get(root.removesuffix("/queues")))["scene_version_id"]
    publish(hub, scene, q["plans"], 6)
    rid = run(store.root)["releases"][0]["release_id"]
    args = store.root, q["queue_id"], rid
    with pytest.raises(ValueError, match="次数"):
        run(*args, points=1)
    result = run(*args, points=1, rehearsal=True)
    assert result["official_pairs"] == 600 and "工位演练" in result["scope"]
    new_id = newer["selected"][0]["package_id"]
    assert result["rehearsal"] == {
        "starts": 2,
        "review_submissions": 2,
        "interrupted": [],
        "rejected": [
            {
                "visit": 1,
                "ordinal": 6,
                "package_id": old["package_id"],
                "reason": "序号不全",
                "next_package_id": new_id,
            }
        ],
    }
    with store.transaction(True) as cx:
        cx.execute(
            "UPDATE package SET previous_package_id=NULL WHERE package_id=?", (new_id,)
        )
    with pytest.raises(ValueError, match="复采链"):
        run(*args, points=1, rehearsal=True)


def test_rehearsal_expiry_before_trigger(hub, monkeypatch):
    store = hub.app.state.store
    release = coordinator.release

    def expired(cx, key, generation):
        with monkeypatch.context() as patch:
            patch.setattr(joint_lock, "now", lambda: 2**60)
            return release(cx, key, generation)

    with simulate(store):
        ready(hub)
        root, scope = six(hub, points=1)
        path = save(hub, root, {**scope, "review": "visit"})
        q = checked(hub.get(path))
        with monkeypatch.context() as patch:
            patch.setattr(coordinator, "release", expired)
            begin(hub, path, q)
            deadline = time.monotonic() + 20
            while (state := checked(hub.get(path)))["state"] == "running":
                assert time.monotonic() < deadline
                time.sleep(0.1)
        line = state["visits"][0]["lines"][0]
        assert line["failure"] == "QUEUE_CHANGED" and not line["package_id"]
        token = begin(hub, path, state)
        state = wait_review(hub, path, token)
        body = selection(hub, state["visits"][0], token)
        checked(post(hub, path + "/reviews", body, state["version"]))
    scene = checked(hub.get(root.removesuffix("/queues")))["scene_version_id"]
    publish(hub, scene, q["plans"], 6)
    rid = run(store.root)["releases"][0]["release_id"]
    args = store.root, q["queue_id"], rid
    result = run(*args, points=1, rehearsal=True)
    assert result["official_pairs"] == 600
    assert result["rehearsal"]["interrupted"][0]["run_id"] == line["run_id"]
    with store.transaction(True) as cx:
        cx.execute("UPDATE run SET failure='UNKNOWN' WHERE run_id=?", (line["run_id"],))
    with pytest.raises(ValueError, match="中断记录"):
        run(*args, points=1, rehearsal=True)


def test_single_phone_copy_is_separate_from_q01(hub, tmp_path):
    store = hub.app.state.store
    with simulate(store):
        ready(hub)
        root, scope = six(hub, points=1)
        # The fifth combination is CH11 HE SU.
        path = save(hub, root, {**scope, "task_ids": scope["task_ids"][4:5]})
        q = checked(hub.get(path))
        token = begin(hub, path, q)
        state = wait_review(hub, path, token)
        confirmed = selection(hub, state["visits"][0], token)
        checked(post(hub, path + "/reviews", confirmed, state["version"]))
    scene = checked(hub.get(root.removesuffix("/queues")))["scene_version_id"]
    blob = publish(hub, scene, q["plans"], 1, groups=1)
    copy = tmp_path / "phone.h5"
    copy.write_bytes(blob)
    sha = sha256(blob).hexdigest()
    args = store.root, q["queue_id"]
    before = run(store.root)
    counts = run(*args, phone_copy=copy, sha256=sha)
    assert counts["simulated_links"] == 3 and "F01" in counts["scope"]
    assert counts["official_pairs"] == 100 and counts["items"] == 2
    assert "release_id" not in counts
    assert "calibration" not in counts
    calibrated = run(*args, phone_copy=copy, sha256=sha, check_template=True)
    result = calibrated["calibration"]
    assert result["official_complex_values"] == 48400
    assert result["raw_frames"] >= 200
    assert 0 < result["phase_comparisons"] <= 24200
    assert result["max_phase_error_deg"] < 1e-4
    with pytest.raises(ValueError, match="单点副本"):
        run(*args, check_template=True)
    assert run(store.root) == before and copy.read_bytes() == blob
    rid = before["releases"][0]["release_id"]
    with pytest.raises(ValueError, match="次数"):
        run(*args, rid)
    with pytest.raises(ValueError, match="混用"):
        run(*args, rid, phone_copy=copy, sha256=sha)
    with pytest.raises(ValueError, match="摘要"):
        run(*args, phone_copy=copy, sha256="0" * 64)
    with h5py.File(copy, "r+") as f:
        pkg = next(iter(f["packages"].values()))
        lane = next(iter(pkg["items"].values()))
        lane["cfr_raw"][0, 0] += 1j
    with pytest.raises(ValueError, match="原始复数值"):
        run(*args, phone_copy=copy, sha256=sha256(copy.read_bytes()).hexdigest())
