"""Job-specific layouts and the boundary between mutable sites and captured plans."""

import struct
from copy import deepcopy

import pytest
from test_hub import create, headers
from test_hub import hub as hub_fixture
from test_plans import checked, publish, setup_job
from test_publication import sample
from test_recording import Bench
from test_scene import upload

from csi_lab.store import uid
from tools.acceptance.support import FRAME

hub = hub_fixture
ROUTES = [("locations", "location_id"), ("tx-sites", "tx_site_id")]


def layout(hub, scene_id, name, **options):
    data = checked(
        hub.post(
            f"scenes/{scene_id}/layouts",
            headers=headers(name),
            json={"name": name, **options},
        )
    )
    return "jobs/" + data["job_id"]


def patch(hub, url, snapshot, key, **changes):
    return hub.patch(
        url,
        headers=headers(key),
        json={"base_hash": snapshot["layout_hash"], **changes},
    )


def edit(site, key, **changes):
    fields = {k: site[k] for k in ("code", "xyz_m", "reference", "note")}
    return {"id": site[key], **fields, **changes}


def rejected(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("with_model", [False, True])
def test_initialize_project_and_first_layout_are_atomic(hub, with_model):
    request = {
        "project": {"name": "首个项目", "place": "教学楼", "owner": "test"},
        "scene": {"description": "教室", "frame": FRAME, "model_asset_id": uid()},
    }
    endpoint = "projects/initialize"
    rejected(
        hub.post(endpoint, headers=headers("unknown-model"), json=request),
        404,
        "NOT_FOUND",
    )
    # Model lookup occurs after the Project insert, inside the same transaction.
    with hub.app.state.store.transaction() as cx:
        for table in ("project", "scene_version", "job", "asset_usage"):
            assert not cx.execute(f"SELECT 1 FROM {table}").fetchone()
    del request["scene"]["model_asset_id"]
    if with_model:
        blob = bytes(80) + struct.pack(
            "<I12fH", 1, 0, 0, 1, 0, 0, 0, 6.4, 0, 0, 0, 12.3, 0, 0
        )
        asset = checked(upload(hub, "room.stl", blob, "model"))
        request["scene"].update(model_asset_id=asset["asset_id"], first_job="北侧")
    options = {"headers": headers("initialize"), "json": request}
    response = hub.post(endpoint, **options)
    assert response.status_code == 201, response.text
    assert checked(hub.post(endpoint, **options)) == response.json()
    (project,) = checked(hub.get("projects"))["items"]
    assert project == response.json()
    (scene,) = checked(hub.get(f"projects/{project['project_id']}/scenes"))["items"]
    assert scene["model_asset_id"] == request["scene"].get("model_asset_id")
    (job,) = checked(hub.get(f"scenes/{scene['scene_version_id']}/jobs"))["items"]
    assert job["name"] == ("北侧" if with_model else "Job 01")
    assert job["independent_layout"] and not job["layout_locked"]


def test_project_model_reused_by_empty_and_copied_layouts(hub):
    blob = bytes(80) + struct.pack(
        "<I12fH", 1, 0, 0, 1, 0, 0, 0, 6.4, 0, 0, 0, 12.3, 0, 0
    )
    model = checked(upload(hub, "room.stl", blob, "file"))["asset_id"]
    project = checked(create(hub))["id"]
    scenes = f"projects/{project}/scenes"
    sid = checked(
        hub.post(
            scenes,
            headers=headers("scene"),
            json={
                "description": "教四",
                "frame": FRAME,
                "model_asset_id": model,
                "first_job": "First",
            },
        )
    )["scene_version_id"]
    (first,) = checked(hub.get(f"scenes/{sid}/jobs"))["items"]
    source = "jobs/" + first["job_id"]
    point = {"code": "P001", "xyz_m": [1, 2, 3], "reference": "天线中心"}
    for route, _ in ROUTES:
        checked(
            hub.post(
                f"{source}/{route}", headers=headers(route), json={"items": [point]}
            )
        )
    empty = layout(hub, sid, "Blank")
    copied = layout(hub, sid, "Clone", copy_job_id=first["job_id"])
    for root in (source, empty, copied):
        job = checked(hub.get(root))
        assert job["scene_version_id"] == sid
        assert job["independent_layout"] and not job["scope"]["tx_site_ids"]
    for route, key in ROUTES:
        assert not checked(hub.get(f"{empty}/{route}"))["items"]
        (a,) = checked(hub.get(f"{source}/{route}"))["items"]
        (b,) = checked(hub.get(f"{copied}/{route}"))["items"]
        assert a[key] != b[key]
        assert all(a[k] == b[k] == v for k, v in point.items())
    (scene,) = checked(hub.get(scenes))["items"]
    assert scene["model_asset_id"] == model
    assert hub.get(f"assets/{model}/content").content == blob


@pytest.fixture
def editable_copy(hub):
    """Use a legacy shared layout as the source and configure a fresh private Job."""
    original, data = setup_job(hub)
    root = layout(
        hub, original["scene_version_id"], "Copy", copy_job_id=original["job_id"]
    )
    tx = checked(hub.get(root + "/tx-sites"))["items"]
    rx = checked(hub.get(root + "/locations"))["items"]
    config = {
        **original["scope"],
        "name": "Copy",
        "tx_site_ids": [s["tx_site_id"] for s in tx],
    }

    data["combinations"] = ["0.0.0"]
    data["stations"] = data["stations"][:1]
    for role, site in zip(data["stations"][0]["rx"], rx):
        role["location_id"] = site["location_id"]
    return root, config, data, original


def hashes(hub, root):
    return {
        role + "_hash": checked(hub.get(root + "/" + route))["layout_hash"]
        for role, route in (("tx", "tx-sites"), ("rx", "locations"))
    }


@pytest.fixture
def independent(hub, editable_copy):
    root, config, data, original = editable_copy
    checked(
        hub.post(root + "/lock-layout", headers=headers("lock"), json=hashes(hub, root))
    )
    job = checked(hub.put(root, headers=headers("configure", 2), json=config))
    return root, job, data, original


@pytest.mark.parametrize("route,key", ROUTES)
def test_swap_reorder_delete_and_stale_layout(hub, editable_copy, route, key):
    root, _, _, original = editable_copy
    url = f"{root}/{route}"
    source = f"jobs/{original['job_id']}/{route}"
    other = checked(hub.get(source))
    before = checked(hub.get(url))
    a, b, *rest = before["items"]
    order = [b[key], a[key], *(s[key] for s in rest)]
    checked(
        patch(
            hub,
            url,
            before,
            "swap",
            updates=[
                edit(a, key, code=b["code"], xyz_m=[7, 8, 9]),
                edit(b, key, code=a["code"]),
            ],
            order_ids=order,
        )
    )
    after = checked(hub.get(url))
    assert [s[key] for s in after["items"]] == order
    assert [s["code"] for s in after["items"][:2]] == [a["code"], b["code"]]
    assert after["items"][1]["xyz_m"] == [7, 8, 9]
    if route == "tx-sites":
        assert checked(hub.get(root))["scope"]["tx_site_ids"] == []
    rejected(
        patch(hub, url, before, "stale", delete_ids=[a[key]]), 409, "LAYOUT_CHANGED"
    )
    rejected(
        patch(hub, url, after, "foreign", delete_ids=[other["items"][0][key]]),
        422,
        "BAD_SITE",
    )
    assert checked(hub.get(url)) == after
    checked(patch(hub, url, after, "remove", delete_ids=[a[key]]))
    remaining = checked(hub.get(url))["items"]
    assert [s[key] for s in remaining] == [k for k in order if k != a[key]]
    assert [s["sort_order"] for s in remaining] == list(range(1, len(order)))
    if route == "tx-sites":
        assert checked(hub.get(root))["scope"]["tx_site_ids"] == []
    assert checked(hub.get(source)) == other


def test_foreign_point_cannot_enter_plan(hub, independent):
    root, job, data, original = independent
    foreign = "jobs/" + original["job_id"]
    tx = original["scope"]["tx_site_ids"][0]
    config = {**job["scope"], "tx_site_ids": [tx]}
    rejected(
        hub.put(root, headers=headers("other-tx", job["version"]), json=config),
        422,
        "BAD_TX",
    )
    rx = checked(hub.get(foreign + "/locations"))["items"][0]
    data["stations"][0]["rx"][0]["location_id"] = rx["location_id"]
    result = checked(hub.post(root + "/task-preview", json=data))
    assert result["matrix"][0]["error"]["code"] == "BAD_SITE"
    assert result["tasks"] == 0


@pytest.mark.parametrize("route,key", ROUTES)
def test_coordinate_change_invalidates_layout_confirmation(
    hub, editable_copy, route, key
):
    root, config, _, _ = editable_copy
    snapshot = hashes(hub, root)
    rejected(
        hub.put(root, headers=headers("early"), json=config), 409, "CONFIRM_LAYOUT"
    )
    url = f"{root}/{route}"
    state = checked(hub.get(url))
    update = edit(state["items"][0], key, xyz_m=[4, 5, 6])
    checked(patch(hub, url, state, "move", updates=[update]))
    rejected(
        hub.post(root + "/lock-layout", headers=headers("stale"), json=snapshot),
        409,
        "LAYOUT_CHANGED",
    )
    checked(
        hub.post(root + "/lock-layout", headers=headers("new"), json=hashes(hub, root))
    )
    rejected(
        hub.post(
            url,
            headers=headers("more"),
            json={"code": "new", "xyz_m": [0, 0, 0], "reference": "x"},
        ),
        409,
        "LAYOUT_LOCKED",
    )
    assert not checked(hub.get(root + "/tasks"))["items"]


def test_task_locks_entire_layout_and_preserves_history(hub, independent):
    root, job, data, _ = independent
    preview = checked(hub.post(root + "/task-preview", json=data))
    data["preview_hash"] = preview["preview_hash"]
    (task,) = checked(
        hub.post(root + "/tasks", headers=headers("expand", job["version"]), json=data)
    )["items"]
    checked(publish(hub, task))
    plan = f"plans/{task['plan_version_id']}/stations"
    before = checked(hub.get(plan))
    for route, key in ROUTES:
        url = f"{root}/{route}"
        state = checked(hub.get(url))
        a = state["items"][0]
        assert a["locked"]
        rejected(
            patch(hub, url, state, "delete-" + route, delete_ids=[a[key]]),
            409,
            "LAYOUT_LOCKED",
        )
        rejected(
            patch(
                hub,
                url,
                state,
                "edit-" + route,
                updates=[edit(a, key, xyz_m=[9, 8, 7])],
            ),
            409,
            "LAYOUT_LOCKED",
        )
        assert checked(hub.get(url)) == state
    url = root + "/locations"
    state = checked(hub.get(url))
    free = state["items"][-1]
    assert free["locked"]
    rejected(
        patch(hub, url, state, "unused", delete_ids=[free["location_id"]]),
        409,
        "LAYOUT_LOCKED",
    )
    assert checked(hub.get(plan)) == before


def add_task(hub, root, version, data):
    preview = checked(hub.post(root + "/task-preview", json=data))
    assert preview["tasks"] == 1
    result = checked(
        hub.post(
            root + "/tasks",
            json={**data, "preview_hash": preview["preview_hash"]},
            headers=headers(uid(), version),
        )
    )
    (task,) = result["items"]
    checked(publish(hub, task))
    return checked(hub.get("tasks/" + task["task_id"]))


def test_append_earlier_tx_preserves_task_ids_and_combo_indices(hub, editable_copy):
    root, config, data, _ = editable_copy
    first, second = config["tx_site_ids"]
    snapshot = hashes(hub, root)
    lock = checked(
        hub.post(root + "/lock-layout", headers=headers("lock"), json=snapshot)
    )
    job = checked(
        hub.put(
            root,
            headers=headers("subset", lock["version"]),
            json={**config, "tx_site_ids": [second]},
        )
    )
    old = add_task(hub, root, job["version"], data)
    assert (old["tx_site_id"], old["combination"]) == (second, "0.0.0")
    plan = f"plans/{old['active_plan_version_id']}/stations"
    stations = checked(hub.get(plan))
    extra = {"tx_site_ids": [first]}
    endpoint = root + "/extend-tx"
    version = checked(hub.get(root))["version"]
    expanded = checked(hub.post(endpoint, json=extra, headers=headers("add", version)))
    assert expanded["scope"]["tx_site_ids"] == [second, first]
    rejected(
        hub.post(endpoint, json=extra, headers=headers("repeat", expanded["version"])),
        422,
        "BAD_TX",
    )
    available = checked(hub.post(root + "/task-preview", json=data))
    assert available["matrix"][0]["created"] and not available["tasks"]
    rejected(
        hub.post(
            root + "/tasks",
            json={**data, "preview_hash": available["preview_hash"]},
            headers=headers("duplicate", expanded["version"]),
        ),
        422,
        "BAD_MATRIX",
    )
    new = add_task(hub, root, expanded["version"], {**data, "combinations": ["1.0.0"]})
    assert (new["tx_site_id"], new["combination"]) == (first, "1.0.0")
    assert new["task_id"] != old["task_id"]
    # Editing the second task must not silently replace the first combination.
    rejected(
        hub.put(
            "tasks/" + new["task_id"] + "/settings",
            headers=headers("duplicate-edit", new["version"]),
            json={
                "tx_site_id": second,
                "signal": config["radio_options"][0],
                "capture": new["capture"],
                "devices": config["device_sets"][0],
            },
        ),
        409,
        "DUPLICATE_TASK",
    )
    assert checked(hub.get(root + "/tasks"))["items"] == [old, new]
    assert checked(hub.get(plan)) == stations
    assert hashes(hub, root) == snapshot


def settings(scope):
    return {
        "tx_site_id": scope["tx_site_ids"][1],
        "signal": {"channel": 6, "mode_id": 4, "period_us": 20000},
        "capture": {"target_count": 200, "settle_ms": 900},
        "devices": deepcopy(scope["device_sets"][0]),
    }


def test_edit_published_task_before_first_capture(hub, independent):
    root, job, data, _ = independent
    old = add_task(hub, root, job["version"], data)
    plan = f"plans/{old['active_plan_version_id']}/stations"
    stations = checked(hub.get(plan))
    changes = settings(job["scope"])
    a, b = changes["devices"]["rx"]
    a["device_id"], b["device_id"] = b["device_id"], a["device_id"]
    url = "tasks/" + old["task_id"] + "/settings"
    updated = checked(
        hub.put(url, headers=headers("settings", old["version"]), json=changes)
    )
    assert updated["task_id"] == old["task_id"]
    assert updated["active_plan_version_id"] == old["active_plan_version_id"]
    assert updated["version"] == old["version"] + 1
    assert updated["tx_site_id"] == changes["tx_site_id"]
    assert changes["capture"].items() <= updated["capture"].items()
    assert changes["signal"].items() <= updated["radio"].items()
    assert updated["radio"]["rx"] == [a, b]
    new_scope = checked(hub.get(root))["scope"]
    assert new_scope["device_sets"][0] == job["scope"]["device_sets"][0]
    assert new_scope["device_sets"][-1] == changes["devices"]
    assert checked(hub.get(plan)) == stations
    with hub.app.state.store.transaction() as cx:
        lanes = dict(
            cx.execute(
                "SELECT role,device_id FROM task_rx WHERE task_id=?", (old["task_id"],)
            )
        )
    assert lanes == {r["role"]: r["device_id"] for r in (a, b)}
    assert (
        hub.put(url, headers=headers("stale", old["version"]), json=changes).status_code
        == 412
    )
    preview = checked(hub.post(root + "/task-preview", json=data))
    assert [r["combination"] for r in preview["matrix"] if r["created"]] == [
        updated["combination"]
    ]
    assert preview["tasks"] == 1  # Old combination is free to use again.


def test_task_settings_cannot_relabel_previous_recordings(hub):
    bench = Bench(hub)
    sample(bench, "accepted")
    task_url = "tasks/" + bench.task
    old = checked(hub.get(task_url))
    job_url = "jobs/" + old["job_id"]
    job = checked(hub.get(job_url))
    changes = settings(job["scope"])
    for phase, code in (("active", "SESSION_BUSY"), ("closed", "HAS_RUNS")):
        if phase == "closed":
            with bench.store.transaction(True) as cx:
                cx.execute(
                    "UPDATE session SET state='closed',ended_at=1 WHERE session_id=?",
                    (bench.session,),
                )
        rejected(
            hub.put(
                task_url + "/settings",
                headers=headers(phase, old["version"]),
                json=changes,
            ),
            409,
            code,
        )
        assert checked(hub.get(task_url)) == old
        assert checked(hub.get(job_url)) == job
    assert checked(hub.get("packages/" + bench.pid))["status"] == "accepted"
