"""Exercise destructive routes only against a fresh tempfile Hub."""

import json
import struct
from pathlib import Path
from threading import Event

import h5py
import pytest
from test_hub import create, headers
from test_hub import hub as hub_fixture
from test_layouts import layout
from test_plans import checked, setup_job
from test_publication import sample, start, wait
from test_recording import Bench
from test_scene import upload

from csi_lab import hdf, removal
from csi_lab.store import uid
from tools.acceptance.support import FRAME

hub = hub_fixture


def browse(hub, kind, **filters):
    return checked(hub.get("manage/" + kind, params=filters))


def impact(hub, path):
    return checked(hub.get("manage/" + path + "/impact"))


def recycle(hub, path, plan, key=None):
    return hub.post(
        "manage/" + path + "/recycle",
        json={"token": plan["token"], "reason": "实验室整理"},
        headers=headers(key or uid(), plan.get("version", 1)),
    )


def expire(hub, batch):
    with hub.app.state.store.transaction(True) as cx:
        cx.execute("UPDATE recycle SET expires_at=1 WHERE recycle_id=?", (batch,))
    path = "recycle/" + batch
    check = checked(hub.get(path + "/impact"))
    return hub.post(
        path + "/purge",
        json={"token": check["token"], "confirm": "永久清除"},
        headers=headers(uid(), 1),
    )


def remove(hub, path, plan, key=None):
    # Exercise real cleanup only after a distinct, manually confirmed due-date preview.
    result = recycle(hub, path, plan, key)
    if result.is_success and not result.headers.get("Idempotency-Replayed"):
        checked(expire(hub, checked(result)["recycle_id"]))
    return result


def stop(b):
    with b.store.transaction(True) as cx:
        cx.execute(
            "UPDATE session SET state='closed',ended_at=1 WHERE session_id=?",
            (b.session,),
        )


def verify(hub):
    store = hub.app.state.store
    with store.transaction() as cx:
        assert not cx.execute("pragma foreign_key_check").fetchall()
        assert not cx.execute("SELECT * FROM file_cleanup").fetchall()
        paths = {
            store.root / f[0] for f in cx.execute("SELECT relative_path FROM asset")
        }
        assert paths == {p for p in (store.root / "objects").rglob("*") if p.is_file()}


def test_browser_search_details_rename_and_notes(hub):
    b = Bench(hub)
    sample(b, "accepted")
    pid = b.pid
    for kind, expected in (
        ("projects", 1),
        ("jobs", 1),
        ("tasks", 4),
        ("packages", 1),
        ("items", 2),
    ):
        assert browse(hub, kind)["total"] == expected
    (project,) = browse(hub, "projects")["items"]
    assert (
        project["job_count"],
        project["task_count"],
        project["package_count"],
        project["item_count"],
    ) == (1, 4, 1, 2)
    (job,) = browse(hub, "jobs", project_id=project["id"])["items"]
    assert (job["task_count"], job["package_count"], job["item_count"]) == (4, 1, 2)
    task = next(
        row
        for row in browse(hub, "tasks", job_id=job["id"])["items"]
        if row["id"] == b.task
    )
    assert (task["package_count"], task["item_count"]) == (1, 2)
    (pkg,) = browse(hub, "packages", task_id=b.task, status="accepted")["items"]
    assert (pkg["station_id"], pkg["matched"], pkg["ordinal"]) == (b.station, 100, 1)
    item = browse(hub, "items", package_id=pid, offset=1, limit=1)["items"][0]
    assert item["id"] == b.items[item["role"]]
    assert (
        item["location_code"] and item["device_label"] and item["job_id"] == job["id"]
    )
    assert browse(hub, "items", project_id=uid())["total"] == 0
    for kind, row, data in (
        ("jobs", job, {"name": "测试 1"}),
        ("tasks", task, {"name": "tx-b"}),
        ("packages", pkg, {"note": "校准组"}),
        ("items", item, {"note": "板载天线"}),
    ):
        url = f"manage/{kind}/{row['id']}"
        result = checked(
            hub.patch(url, json=data, headers=headers(uid(), row["version"]))
        )
        assert data.items() <= result.items()
        for field in ("scope", "radio", "placement"):
            if field in row:
                assert isinstance(result[field], dict)
        assert (
            hub.patch(
                url, json=data, headers=headers(uid(), row["version"])
            ).status_code
            == 412
        )
        assert (
            browse(hub, kind, q=next(iter(data.values())))["items"][0]["id"]
            == row["id"]
        )
    assert checked(hub.get("jobs/" + job["id"]))["scope"]["name"] == "测试 1"
    assert browse(hub, "items", q="TX-B")["total"] == 2
    assert (
        hub.patch(
            "manage/items/" + item["id"],
            json={"record_count": 0},
            headers=headers(uid()),
        ).status_code
        == 422
    )
    assert checked(hub.get("items/" + item["id"] + "/frames"))["items"]


@pytest.mark.parametrize("kind", ["projects", "jobs", "tasks"])
def test_cascade_keeps_unrelated_and_rejects_stale_previews(hub, kind):
    b = Bench(hub)
    review = sample(b, "accepted")
    checked(b.review("rejected", review["review_id"]))
    sample(b, "accepted")
    other = checked(create(hub, key=uid(), name="保留"))["id"]
    row = next(r for r in browse(hub, kind)["items"] if r["package_count"])
    path = kind + "/" + row["id"]
    old = impact(hub, path)
    assert old["blocked"] and remove(hub, path, old).status_code == 409
    stop(b)
    first = impact(hub, path)
    assert (
        not first["blocked"]
        and first["counts"]["packages"] == 2
        and first["counts"]["items"] == 4
    )
    checked(
        hub.patch(
            "manage/items/" + b.items["A"],
            json={"note": "已修订"},
            headers=headers(uid()),
        )
    )
    assert remove(hub, path, first).status_code == 409
    assert remove(hub, path, {**first, "token": "不正确"}).status_code == 409
    assert checked(hub.get("packages/" + b.pid))["status"] == "accepted"
    final = impact(hub, path)
    key = uid()
    checked(remove(hub, path, final, key))
    assert remove(hub, path, final, key).headers["Idempotency-Replayed"] == "true"
    assert hub.get("packages/" + b.pid).status_code == 404
    assert hub.get("items/" + b.items["B"]).status_code == 404
    assert hub.get("tasks/" + b.task).status_code == 404
    assert hub.get("projects/" + other).status_code == 200
    assert browse(hub, "tasks")["total"] == (3 if kind == "tasks" else 0)
    assert browse(hub, "jobs")["total"] == (1 if kind == "tasks" else 0)
    assert browse(hub, "projects")["total"] == (1 if kind == "projects" else 2)
    assert checked(hub.get("sessions/" + b.session))["generation"] == 1
    verify(hub)


def test_remove_one_paired_sample_updates_chain_progress_and_dedup(hub):
    b = Bench(hub)
    sample(b, "rejected")
    first = b.pid
    sample(b, "accepted")
    target = b.pid
    target_item = b.items["B"]
    pkg = checked(hub.get("packages/" + target))
    checked(
        hub.post(
            "packages/" + target + "/annotations",
            json={"note": "补记"},
            headers=headers(uid(), pkg["version"]),
        )
    )
    quality = checked(
        hub.post(
            "packages/" + target + "/quality",
            json={},
            headers=headers(uid(), pkg["version"] + 1),
        )
    )
    sample(b, "rejected")
    last = b.pid
    stop(b)
    path = "items/" + target_item
    plan = impact(hub, path)
    assert (
        plan["counts"]["items"] == 2
        and plan["counts"]["packages"] == 1
        and not plan["counts"]["stations"]
    )
    assert b.stats()["completed"] == 1
    checked(remove(hub, path, plan))
    assert checked(hub.get("packages/" + last))["previous_package_id"] == first
    assert checked(hub.get("runs/" + b.key))["previous_package_id"] == first
    assert hub.get("works/" + quality["work_id"]).status_code == 404
    assert b.stats()["completed"] == 0 and b.stats()["retry"] == 1
    assert browse(hub, "items")["total"] == 4
    # The three recordings share content-addressed raw blocks and an index.
    assert checked(hub.get("items/" + b.items["B"] + "/frames"))["items"]
    for pid in (last, first):
        path = "packages/" + pid
        checked(remove(hub, path, impact(hub, path)))
        verify(hub)
    assert b.stats()["unvisited"] == 12 and b.stats()["retry"] == 0


def test_private_layout_deletion_preserves_shared_and_sibling_points(hub):
    job, _ = setup_job(hub)
    for name in ("Private", "Keep"):
        layout(hub, job["scene_version_id"], name, copy_job_id=job["job_id"])
    row = browse(hub, "jobs", q="Private")["items"][0]
    path = "jobs/" + row["id"]
    plan = impact(hub, path)
    assert plan["counts"]["rx_points"] == 13 and plan["counts"]["tx_points"] == 2
    checked(remove(hub, path, plan))
    assert browse(hub, "jobs")["total"] == 2
    for sibling in browse(hub, "jobs")["items"]:
        assert (
            len(checked(hub.get("jobs/" + sibling["id"] + "/locations"))["items"]) == 13
        )
    verify(hub)


def test_dataset_files_and_unchanged_release(hub):
    b, path, _, sha = start(hub)
    args = {"validation_hash": sha, "completeness": "partial", "note": "测试"}
    rid = checked(hub.post(path + "/releases", json=args, headers=headers(uid(), 2)))[
        "release_id"
    ]
    assert wait(hub, rid)["state"] == "ready"
    view = checked(hub.post("views", json={"release_id": rid}))
    output = b.store.root / "exports" / f"{rid}.h5"
    assert output.is_file()
    stop(b)
    # A different Package from the same plan must not remove this frozen output.
    old = browse(hub, "packages", status="rejected")["items"][0]
    route = "packages/" + old["id"]
    assert not impact(hub, route)["counts"]["releases"]
    checked(remove(hub, route, impact(hub, route)))
    assert checked(hub.get("releases/" + rid))["state"] == "ready" and output.is_file()
    route = "packages/" + b.pid
    plan = impact(hub, route)
    assert plan["counts"]["releases"] == 1 and plan["counts"]["updated_datasets"] == 1
    assert "已发布" in plan["blocked"]
    assert remove(hub, route, plan).status_code == 409
    assert output.exists()
    assert hub.get("views/" + view["view_id"]).status_code == 200
    assert hub.get("releases/" + rid).status_code == 200
    assert checked(hub.get(path + "/selection"))["rounds"] == {b.pid: 1}
    route = "tasks/" + b.task
    assert remove(hub, route, impact(hub, route)).status_code == 409
    verify(hub)


def test_cleanup_skips_outside_path_and_retries_after_io_error(hub, monkeypatch):
    b = hub.app.state.store
    target = b.root / "exports" / f"{uid()}.h5"
    protected = b.root / "sensitive"
    for f in (target, protected):
        f.write_bytes(b"data")
    with b.transaction(True) as cx:
        cx.executemany(
            "INSERT INTO file_cleanup VALUES(?)",
            [(target.relative_to(b.root).as_posix(),), ("exports/../sensitive",)],
        )
    with monkeypatch.context() as p:

        def denied(*args, **kw):
            raise PermissionError()

        p.setattr(Path, "unlink", denied)
        removal.cleanup(b)
    assert target.exists() and protected.exists()
    removal.cleanup(b)
    assert not target.exists() and protected.exists()


def test_project_model_survives_sibling_delete(hub):
    blob = bytes(80) + struct.pack(
        "<I12fH", 1, 0, 0, 1, 0, 0, 0, 6.4, 0, 0, 0, 12.3, 0, 0
    )
    model = checked(upload(hub, "floor.stl", blob, uid()))["asset_id"]

    def prepare(name):
        return checked(
            hub.post(
                "projects/initialize",
                headers=headers(uid()),
                json={
                    "project": {"name": name, "place": "教四", "owner": "lab"},
                    "scene": {
                        "description": "115",
                        "frame": FRAME,
                        "model_asset_id": model,
                    },
                },
            )
        )

    first = prepare("第一组")
    other = prepare("保留组")
    pid = first["project_id"]
    edited = checked(
        hub.patch(
            f"projects/{pid}",
            headers=headers(uid(), first["version"]),
            json={
                "name": "归档样品",
                "place": "教四 115",
                "description": "明亮",
                "owner": "PM",
                "note": "辅助",
            },
        )
    )
    assert (
        edited["name"] == "归档样品"
        and edited["place"] == "教四 115"
        and edited["note"] == "辅助"
    )
    checked(remove(hub, f"projects/{pid}", impact(hub, f"projects/{pid}")))
    assert hub.get(f"assets/{model}/content").content == blob
    scene = checked(hub.get(f"projects/{other['project_id']}/scenes"))["items"][0]
    with hub.app.state.store.transaction() as cx:
        uses = set(
            cx.execute(
                "SELECT owner_id FROM asset_usage WHERE owner_type IN ('project','scene_version')"
            )
        )
        assert {u[0] for u in uses} == {other["project_id"], scene["scene_version_id"]}
    verify(hub)


def test_running_release_blocks_delete_and_uses_frozen_notes(hub, monkeypatch):
    b, path, _, sha = start(hub)
    stop(b)
    iid = b.items["A"]
    args = {"validation_hash": sha, "completeness": "partial", "note": "测试"}

    def annotate(version, note):
        checked(
            hub.patch(
                "manage/items/" + iid,
                json={"note": note},
                headers=headers(uid(), version),
            )
        )

    annotate(1, "初次审核")
    assert (
        hub.post(path + "/releases", json=args, headers=headers(uid(), 2)).status_code
        == 409
    )
    args["validation_hash"] = checked(hub.post(path + "/validate", json={}))[
        "validation_hash"
    ]
    entered, advance = Event(), Event()
    export = hdf.export

    def hold(*args):
        entered.set()
        assert advance.wait(15)
        export(*args)

    monkeypatch.setattr(hdf, "export", hold)
    rid = checked(hub.post(path + "/releases", json=args, headers=headers(uid(), 2)))[
        "release_id"
    ]
    route = "jobs/" + browse(hub, "jobs")["items"][0]["job_id"]
    try:
        assert entered.wait(10)
        plan = impact(hub, route)
        assert "发布" in plan["blocked"] and plan["counts"]["releases"] == 1
        assert remove(hub, route, plan).status_code == 409
        annotate(2, "导出期间补充")
    finally:
        advance.set()
    assert wait(hub, rid)["state"] == "ready"
    file = b.store.root / "exports" / f"{rid}.h5"
    with h5py.File(file, "r") as f:
        group = next(iter(f["groups"].values()))
        assert (
            json.loads(group["capture/sources"][0, 0, 0])["item"]["note"] == "初次审核"
        )
    assert remove(hub, route, impact(hub, route)).status_code == 409
    assert file.exists()
    verify(hub)


def test_mixed_draft_and_separate_release_survive_deleting_one_task(hub):
    b, path, _, sha = start(hub)
    stop(b)
    args = {"validation_hash": sha, "completeness": "partial", "note": "测试"}
    rid = checked(hub.post(path + "/releases", json=args, headers=headers(uid(), 2)))[
        "release_id"
    ]
    assert wait(hub, rid)["state"] == "ready"
    other = next(r for r in browse(hub, "tasks")["items"] if r["task_id"] != b.task)
    spec = checked(hub.get(path))["spec"]
    spec["plan_version_ids"].append(other["active_plan_version_id"])
    extra = checked(hub.post("datasets", json=spec, headers=headers(uid())))[
        "dataset_id"
    ]
    route = "tasks/" + other["task_id"]
    plan = impact(hub, route)
    assert plan["counts"]["updated_datasets"] == 1
    assert plan["counts"]["releases"] == plan["counts"]["datasets"] == 0
    checked(remove(hub, route, plan))
    assert checked(hub.get("datasets/" + extra))["spec"]["plan_version_ids"] == [b.plan]
    assert checked(hub.get("datasets/" + extra + "/candidates"))["total"] == 1
    assert checked(hub.get("releases/" + rid))["state"] == "ready"
    assert hub.get("releases/" + rid + "/file").status_code == 200
    assert checked(hub.get(path + "/selection"))["rounds"] == {b.pid: 1}
    verify(hub)


def test_rollback_keeps_files_and_agent_cursors_never_rewind(hub):
    b = Bench(hub)
    sample(b, "accepted")
    stop(b)
    with b.store.transaction(True) as cx:
        cx.execute(
            """INSERT INTO node_command(command_id,command_no,node_id,node_instance_id,hub_epoch,session_id,run_id,type,stage,payload,deadline,state,created_at)
            VALUES(?,99,'A','A',?,?,?,'drain','',?,1,'ack',1)""",
            (
                uid(),
                b.store.epoch,
                b.session,
                b.key,
                json.dumps(
                    {"generation": 1, "package_id": b.pid, "assigned_items": b.items}
                ),
            ),
        )
    with pytest.raises(RuntimeError, match="injected"), b.store.transaction(True) as cx:
        removal.Plan(cx, "tasks", b.task).execute(cx)
        raise RuntimeError("injected")
    verify(hub)
    assert checked(hub.get("packages/" + b.pid))["status"] == "accepted"
    route = "tasks/" + b.task
    checked(remove(hub, route, impact(hub, route)))
    with b.store.transaction() as cx:
        cmd = cx.execute(
            "SELECT command_no,run_id,payload FROM node_command WHERE node_id='A'"
        ).fetchone()
        assert cmd["command_no"] == 99 and cmd["run_id"] is None
        assert json.loads(cmd["payload"]) == {"generation": 1}
        assert tuple(
            cx.execute(
                "SELECT generation,task_id FROM session WHERE session_id=?",
                (b.session,),
            ).fetchone()
        ) == (1, None)
    verify(hub)
