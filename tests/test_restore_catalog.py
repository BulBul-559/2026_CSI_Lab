"""R01 rehearsal with temporary snapshots and synthetic CSI only."""

import sqlite3
from contextlib import closing
from pathlib import Path

import h5py
import pytest
from bench_restore import run
from test_calibration import publish
from test_hub import auth, client, headers
from test_joint import save, six
from test_management import impact, recycle, stop
from test_plans import checked
from test_publication import sample, start

from csi_lab import maintenance, reader
from csi_lab.app import create_app
from csi_lab.store import digest, uid


def test_restore_retained_capture_and_frozen_publication(tmp_path):
    root = tmp_path / "source"
    with client(create_app(root, "first")) as c:
        auth(c)
        b, draft, frozen, token = start(c, template=True)
        published = "packages/" + b.pid
        protected = "packages/" + checked(c.get(published))["previous_package_id"]
        release = publish(c, draft, token)
        assert release["state"] == "ready"
        rid = release["release_id"]
        url = "releases/" + rid
        result = c.get(url + "/file").content
        checked(b.review("rejected", frozen["review_id"]))

        # Replace the draft selection. The old H5 must still protect its own source.
        sample(b, "accepted")
        stop(b)
        choice = {"picks": [{"package_id": b.pid, "round_no": 2}]}
        preview = checked(c.post(draft + "/selection-preview", json=choice))
        checked(
            c.put(
                draft + "/selection",
                json={**choice, "preview_hash": preview["preview_hash"]},
                headers=headers(uid(), preview["version"]),
            )
        )
        checked(
            c.post(
                "manage/" + protected + "/protection",
                headers=headers(uid(), impact(c, protected)["version"]),
                json={"reason": "留存对照组"},
            )
        )
        selected = "packages/" + b.pid
        before = checked(c.get(selected))
        with b.store.transaction() as cx:
            manifest = cx.execute(
                "SELECT relative_path FROM asset WHERE asset_id=?",
                (before["manifest_asset_id"],),
            ).fetchone()[0]
        completed = b.stats()
        plan = impact(c, selected)
        assert plan["shared_files"] > 0
        batch = checked(recycle(c, selected, plan))["recycle_id"]
        route = "recycle/" + batch
        checked(
            c.post(route + "/retain", headers=headers(uid()), json={"retained": True})
        )
        listing = checked(c.get("recycle"))
        hidden = b.stats()
        assert completed["completed"] == 1 and hidden["completed"] == 0

    backup = maintenance.backup(root)
    report = maintenance.verify(backup)
    assert manifest in report["files"] and f"exports/{rid}.h5" in report["files"]
    restored = tmp_path / "copy"
    proof = run(backup, restored)
    assert proof["from"] == 17 and proof["reopened"]
    keys = proof["primary_keys"]
    assert keys["recycle"] == keys["data_protection"] == keys["selection"] == 1
    assert keys["hidden"] >= 4
    assert proof["releases_read"] == keys["release"] == 1
    assert proof["indexes_read"] == keys["package"] == 3
    assert proof["frames_read"] == 600
    assert proof["matched_events"] == proof["selected_events"] == 300
    assert proof["h5_links"] == proof["h5_result_rows"] == 2
    assert proof["h5_raw_rows"] == 200

    with client(create_app(restored, "new")) as c:
        auth(c, "new")
        assert checked(c.get("recycle")) == listing
        assert c.get(selected).status_code == 404
        assert checked(c.get("coverage", params={"task_id": b.task})) == hidden
        assert not checked(c.get(draft + "/selection"))["rounds"]
        blocked = c.post(draft + "/validate", json={})
        assert (
            blocked.status_code == 409
            and blocked.json()["error"]["code"] == "SOURCE_RECYCLED"
        )
        assert c.get(url + "/file").content == result
        assert checked(c.get(url))["changed_reviews"] == [before["previous_package_id"]]
        (source,) = checked(c.get(url + "/sources"))["items"]
        assert source["review_id"] == frozen["review_id"]
        for path, reason in ((published, rid), (protected, "留存对照组")):
            plan = impact(c, path)
            assert reason in plan["blocked"]
            assert recycle(c, path, plan).status_code == 409
        checked(c.post(route + "/restore", headers=headers(uid(), 2), json={}))
        assert checked(c.get("coverage", params={"task_id": b.task})) == completed

    with client(create_app(restored, "reopen")) as c:
        auth(c, "reopen")
        after = checked(c.get(selected))
        for field in (
            "index_asset_id",
            "manifest_asset_id",
            "station_id",
            "previous_package_id",
        ):
            assert after[field] == before[field]
        assert checked(c.get(draft + "/selection"))["rounds"] == {b.pid: 2}
        assert checked(c.get("coverage", params={"task_id": b.task})) == completed
        assert checked(c.get(selected + "/events"))["matched"] == 100
        assert not checked(c.get("recycle"))["items"]
    assert maintenance.verify(backup) == report

    # This manifest has no visible owner, but is essential to restoring the batch.
    required = backup / manifest
    data = required.read_bytes()
    required.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    broken = tmp_path / "broken"
    with pytest.raises(ValueError, match="备份文件校验失败"):
        maintenance.restore(backup, broken)
    assert not broken.exists()


@pytest.mark.parametrize("fault", ["processed", "raw", "index"])
def test_rehearsal_rejects_semantic_mismatch_even_with_valid_hashes(
    tmp_path, fault, monkeypatch
):
    root = tmp_path / "source"
    with client(create_app(root, "first")) as c:
        auth(c)
        b, draft, _, token = start(c, layout="independent", strategy="sequence")
        release = publish(c, draft, token)
        assert release["state"] == "ready"
        rid = release["release_id"]
        stop(b)
    backup = maintenance.backup(root)
    restored = tmp_path / "restored"
    # Make the last B sample land on a separate reader page.
    monkeypatch.setattr(reader, "LIMIT", 64 * 242)
    report = run(backup, restored)
    assert report["h5_links"] == 2
    assert report["h5_result_rows"] == report["h5_raw_rows"] == 200

    # Damage only a synthetic restored copy. Recreate the backup to make
    # file-level hashes consistent, so that the replay must catch the error.
    path = restored / "exports" / (rid + ".h5")
    with closing(sqlite3.connect(restored / "lab.sqlite")) as cx, cx:
        if fault == "index":
            cx.execute(
                "UPDATE item SET valid_count=valid_count-1 WHERE item_id=?",
                (b.items["B"],),
            )
            reason = "有效或未配对计数不符"
        else:
            with h5py.File(path, "r+") as f:
                if fault == "processed":
                    data = next(iter(f["groups"].values()))["dataset/cfr"]
                    data[1, -1, -1] += 2
                else:
                    data = f["packages"][b.pid]["items"][b.items["B"]]["cfr_raw"]
                    data[-1, -1] += 2
            cx.execute(
                "UPDATE release SET sha256=?,size_bytes=? WHERE release_id=?",
                (maintenance.sha(path), path.stat().st_size, rid),
            )
            reason = f"H5 {fault} 数值或掩码不符"
    broken = maintenance.backup(restored)
    maintenance.verify(broken)
    with pytest.raises(ValueError, match=reason):
        run(broken, tmp_path / "mismatch")


def test_rehearsal_checks_queue_ownership_even_when_foreign_keys_pass(tmp_path):
    root = tmp_path / "source"
    with client(create_app(root, "first")) as c:
        auth(c)
        base, scope = six(c, points=2, n=2)
        save(c, base, scope)
    backup = maintenance.backup(root)
    restored = tmp_path / "copy"
    keys = run(backup, restored)["primary_keys"]
    assert keys["queue_visit"] == 2 and keys["queue_line"] == 4
    with closing(sqlite3.connect(restored / "lab.sqlite")) as cx, cx:
        cx.execute("PRAGMA foreign_keys=ON")
        cx.execute("UPDATE queue_line SET task_id=?", (scope["task_ids"][0],))
        assert not cx.execute("PRAGMA foreign_key_check").fetchall()
    broken = maintenance.backup(restored)
    with pytest.raises(ValueError, match="联合队列与任务"):
        run(broken, tmp_path / "wrong-task")


def test_restore_pre_recycle_snapshot(tmp_path):
    source = tmp_path / "v12"
    source.mkdir()
    scripts = Path(maintenance.__file__).with_name("migrations")
    with closing(sqlite3.connect(source / "lab.sqlite")) as cx, cx:
        for number, path in enumerate(sorted(scripts.glob("*.sql"))[:12], 1):
            text = path.read_text(encoding="utf8")
            cx.executescript(text)
            cx.execute(
                "INSERT INTO schema_migration VALUES(?,?,1)", (number, digest(text))
            )
        cx.execute("PRAGMA user_version=12")
        cx.execute("INSERT INTO project VALUES('p','旧项目','','','','',0,1,1,1)")
    backup = maintenance.backup(source)
    result = run(backup, tmp_path / "copy")
    assert result["from"] == 12 and result["schema"] >= 16 and result["reopened"]
    assert result["primary_keys"]["project"] == 1
    assert result["primary_keys"]["hidden"] == 0
    assert maintenance.verify(backup)["schema"] == 12
