from test_hub import auth, client, headers
from test_hub import hub as fixture
from test_layouts import layout
from test_management import browse, impact, recycle, stop, verify
from test_plans import checked, setup_job
from test_publication import sample, start
from test_recording import Bench

from csi_lab import maintenance, recovery
from csi_lab.app import create_app
from csi_lab.store import uid

hub = fixture


def test_recover_both_lanes_and_coverage(hub):
    b, path, _, _ = start(hub)
    stop(b)
    target = "packages/" + b.pid
    before = checked(hub.get(target))
    chosen = checked(hub.get(path + "/selection"))
    route = "items/" + b.items["A"]
    plan = impact(hub, route)
    assert plan["shared_files"] and plan["counts"]["items"] == 2
    assert (
        hub.request(
            "DELETE",
            "manage/" + route,
            json={"token": plan["token"]},
            headers=headers(uid()),
        ).status_code
        == 409
    )
    key = checked(recycle(hub, route, plan))["recycle_id"]
    assert b.stats()["completed"] == 0 and b.stats()["retry"] == 1
    assert hub.get(target).status_code == 404 and browse(hub, "items")["total"] == 2
    assert checked(hub.get(path + "/candidates"))["total"] == 0
    assert not checked(hub.get(path + "/selection"))["rounds"]
    assert hub.post(path + "/validate", json={}).status_code == 409
    assert key in impact(hub, "tasks/" + b.task)["blocked"]
    batch = "recycle/" + key
    assert hub.get(batch + "/impact").status_code == 409
    checked(
        hub.post(batch + "/retain", json={"retained": True}, headers=headers(uid()))
    )
    assert (
        hub.post(batch + "/restore", json={}, headers=headers(uid())).status_code == 412
    )
    checked(hub.post(batch + "/restore", json={}, headers=headers(uid(), 2)))
    after = checked(hub.get(target))
    for name in [
        "previous_package_id",
        "manifest_asset_id",
        "index_asset_id",
        "station_id",
        "status",
        "plan_version_id",
    ]:
        assert before[name] == after[name]
    assert [i["item_id"] for i in after["items"]] == [
        i["item_id"] for i in before["items"]
    ]
    assert b.stats()["completed"] == 1
    assert checked(hub.get(path + "/selection"))["rounds"] == chosen["rounds"]
    assert not checked(hub.get("recycle"))["items"]
    verify(hub)


def test_retention_and_protection(hub, monkeypatch):
    b = Bench(hub)
    sample(b, "accepted")
    stop(b)
    target = "packages/" + b.pid
    task = "tasks/" + b.task
    parent = impact(hub, task)

    def protect(route, note):
        return checked(
            hub.post(
                "manage/" + route + "/protection",
                headers=headers(uid(), impact(hub, route)["version"]),
                json={"reason": note},
            )
        )

    protect(target, "论文")
    assert "论文" in impact(hub, task)["blocked"]
    assert recycle(hub, task, parent).status_code == 409
    protect(target, "")
    prior = impact(hub, target)
    original = recovery.now
    monkeypatch.setattr(recovery, "now", lambda: original() + recovery.PREVIEW_MS + 20)
    assert recycle(hub, target, prior).status_code == 409
    result = checked(recycle(hub, target, impact(hub, target)))
    route = "recycle/" + result["recycle_id"]
    monkeypatch.setattr(recovery, "now", lambda: result["expires_at"] + 1)
    check = checked(hub.get(route + "/impact"))
    assert (
        hub.post(
            route + "/purge",
            headers=headers(uid()),
            json={"token": check["token"], "confirm": "错误"},
        ).status_code
        == 422
    )
    protect(task, "论文")
    assert (
        hub.post(
            route + "/purge",
            headers=headers(uid()),
            json={"token": check["token"], "confirm": "永久清除"},
        ).status_code
        == 409
    )
    checked(
        hub.post(route + "/retain", headers=headers(uid()), json={"retained": True})
    )
    assert hub.get(route + "/impact").status_code == 409
    checked(hub.post(route + "/restore", headers=headers(uid(), 2), json={}))
    assert "论文" in impact(hub, target)["blocked"]


def test_package_protection_invalidates_both_item_versions(hub):
    b = Bench(hub)
    sample(b, "accepted")
    stop(b)
    package = "packages/" + b.pid
    a, other = ("items/" + b.items[role] for role in "AB")

    def protect(route, reason, version):
        return hub.post(
            "manage/" + route + "/protection",
            headers=headers(uid(), version),
            json={"reason": reason},
        )

    prior = impact(hub, other)["version"]
    checked(protect(a, "待核对", impact(hub, a)["version"]))
    assert protect(other, "", prior).status_code == 412
    versions = {route: impact(hub, route)["version"] for route in (a, other)}
    checked(protect(package, "论文", impact(hub, package)["version"]))
    for route, version in versions.items():
        assert protect(route, "", version).status_code == 412
    plan = impact(hub, package)
    assert "论文" in plan["blocked"]
    assert recycle(hub, package, plan).status_code == 409
    checked(protect(other, "", impact(hub, other)["version"]))
    assert not impact(hub, package)["blocked"]


def test_scene_site_lists_exclude_recycled_job_until_restored(hub):
    job, _ = setup_job(hub)
    scene = job["scene_version_id"]
    route = layout(hub, scene, "Private", copy_job_id=job["job_id"])
    owner = route.split("/")[1]

    def points():
        return {
            (row["job_id"], row[key])
            for endpoint, key in (
                ("locations", "location_id"),
                ("tx-sites", "tx_site_id"),
            )
            for row in checked(hub.get(f"scenes/{scene}/{endpoint}?all_jobs=true"))[
                "items"
            ]
        }

    before = points()
    shared = {point for point in before if point[0] != owner}
    assert shared and shared < before
    batch = checked(recycle(hub, route, impact(hub, route)))["recycle_id"]
    assert points() == shared
    checked(hub.post("recycle/" + batch + "/restore", headers=headers(uid()), json={}))
    assert points() == before


def test_recycled_selection_keeps_draft_scope_until_explicitly_cleared(hub):
    b, path, _, _ = start(hub)
    stop(b)
    route = "packages/" + b.pid
    batch = checked(recycle(hub, route, impact(hub, route)))["recycle_id"]
    other = next(r for r in browse(hub, "tasks")["items"] if r["task_id"] != b.task)
    draft = checked(hub.get(path))
    spec = {**draft["spec"], "plan_version_ids": [other["active_plan_version_id"]]}
    change = hub.patch(path, json=spec, headers=headers(uid(), draft["version"]))
    assert change.status_code == 409
    assert change.json()["error"]["code"] == "SELECTION_EXISTS"
    preview = checked(hub.post(path + "/selection-preview", json={"picks": []}))
    assert preview["removed"] == 1 and preview["added"] == 0
    cleared = checked(
        hub.put(
            path + "/selection",
            json={"picks": [], "preview_hash": preview["preview_hash"]},
            headers=headers(uid(), draft["version"]),
        )
    )
    checked(hub.patch(path, json=spec, headers=headers(uid(), cleared["version"])))
    checked(hub.post("recycle/" + batch + "/restore", headers=headers(uid()), json={}))
    assert not checked(hub.get(path + "/selection"))["rounds"]


def test_backup_recycle(tmp_path):
    root = tmp_path / "original"
    with client(create_app(root, "first")) as c:
        auth(c)
        b = Bench(c)
        sample(b, "accepted")
        stop(b)
        route = "tasks/" + b.task
        mid = checked(c.get("packages/" + b.pid))["manifest_asset_id"]
        batch = checked(recycle(c, route, impact(c, route)))["recycle_id"]
    saved = maintenance.backup(root)
    dest = tmp_path / "restored"
    maintenance.restore(saved, dest)
    with client(create_app(dest, "new")) as c:
        auth(c, "new")
        assert c.get(route).status_code == 404
        checked(
            c.post("recycle/" + batch + "/restore", headers=headers(uid()), json={})
        )
        assert checked(c.get("packages/" + b.pid))["manifest_asset_id"] == mid
        verify(c)
