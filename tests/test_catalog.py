import csv
import io
import json

import h5py
from test_hub import headers
from test_hub import hub as fixture
from test_management import browse, stop
from test_plans import checked
from test_publication import sample, start, wait
from test_recording import Bench

from csi_lab.store import uid

hub = fixture


def query(hub, filters=None, **kw):
    return checked(hub.post("catalog/search", json={"filters": filters or {}, **kw}))


def batch(hub, op, **kw):
    req = {"operation": op, **kw}
    result = checked(hub.post("catalog/preview", json=req))
    return result, hub.post(
        "catalog/execute",
        json={**req, "token": result["token"]},
        headers=headers(uid()),
    )


def test_catalog(hub):
    b = Bench(hub)
    sample(b, "rejected")
    sample(b, "accepted")
    stop(b)
    data = query(hub, limit=1, offset=1)
    assert data["total"] == 4 and data["packages"] == 2
    row = data["items"][0]
    assert row["rssi"] is not None and row["corr"] is not None
    exact = {
        "q": row["id"],
        "role": row["role"],
        "batch": row["session_id"],
        "template": "unknown",
        "device": row["device_id"],
        "rx": row["location_code"],
        "channel": row["channel"],
        "phy": "HE SU",
        "z": row["z"],
        "min_corr": 0,
    }
    assert query(hub, exact)["total"] == 1
    assert query(hub, {"q": "no such entry"})["total"] == 0
    checked(
        hub.post(
            "catalog/filters",
            json={"name": "现场", "filters": exact},
            headers=headers(uid()),
        )
    )
    assert checked(hub.get("catalog/filters"))["items"][0]["filters"]["q"] == row["id"]
    space = checked(
        hub.post("catalog/space", json={"filters": {}, "item_id": row["id"]})
    )
    assert space["scope"]["id"] == row["id"]
    assert sum(len(p["history"]) for p in space["points"]) == 2
    preview, reply = batch(hub, "note", note="确认通道")
    assert preview["affected"] == 2 and checked(reply)["count"] == 2
    assert query(hub, {"q": "确认通道"})["total"] == 4
    checked(
        hub.patch(
            "manage/items/" + row["id"],
            json={"note": "=test,1"},
            headers=headers(uid(), row["version"]),
        )
    )
    a, out = batch(hub, "csv", filters={"status": "accepted"})
    entries = list(csv.DictReader(io.StringIO(checked(out)["csv"].lstrip("\ufeff"))))
    assert len(entries) == a["affected"] == 2 and any(
        r["note"] == "'=test,1" for r in entries
    )
    assert entries[0]["time_UTC"].endswith("+00:00")
    assert entries[0]["plan_version_id"] == b.plan
    p, done = batch(hub, "retake")
    assert p["affected"] == p["jobs"] == 1 and checked(done)["count"] == 1
    key = done.json()["ids"][0]
    assert checked(hub.get("queues/" + key))["review"] == "each"
    rp, moved = batch(hub, "recycle", ids=[row["id"]], note="重复数据")
    assert rp["lanes"] == 2 and checked(moved)["count"] == 1
    assert query(hub)["total"] == 2 and hub.get("queues/" + key).status_code == 404
    checked(
        hub.post(
            "recycle/" + moved.json()["ids"][0] + "/restore",
            json={},
            headers=headers(uid()),
        )
    )
    assert query(hub)["total"] == 4 and hub.get("queues/" + key).status_code == 200


def test_hierarchy_and_catalog_share_search_scope(hub):
    b = Bench(hub)
    sample(b, "rejected")
    sample(b, "accepted")
    stop(b)
    (project,) = browse(hub, "projects")["items"]
    details = {
        "place": "三栋实验室",
        "owner": "甲组",
        "description": "对照房间",
        "note": "项目备注",
    }
    checked(
        hub.patch(
            "projects/" + project["id"],
            json=details,
            headers=headers(uid(), project["version"]),
        )
    )
    for term in (*details.values(), b.task, b.plan, b.station, b.session):
        filters = {"q": f" {term} ", "status": "accepted", "task_id": b.task}
        expected = set(b.items.values())
        assert {r["id"] for r in browse(hub, "items", **filters)["items"]} == expected
        assert {r["id"] for r in query(hub, filters)["items"]} == expected

    path = "packages/" + b.pid
    checked(
        hub.post(
            path + "/annotations",
            json={"role": "B", "note": "现场修订"},
            headers=headers(uid(), checked(hub.get(path))["version"]),
        )
    )
    filters = {"q": "现场修订", "status": "accepted"}
    (tree,) = browse(hub, "items", **filters)["items"]
    (table,) = query(hub, filters)["items"]
    space = checked(
        hub.post("catalog/space", json={"filters": filters, "item_id": table["id"]})
    )
    (point,) = [h for p in space["points"] for h in p["history"]]
    summary, response = batch(hub, "csv", filters=filters)
    (entry,) = csv.DictReader(io.StringIO(checked(response)["csv"].lstrip("\ufeff")))
    assert summary["affected"] == 1
    assert tree["id"] == table["id"] == point["id"] == entry["id"] == b.items["B"]


def test_snapshot_filters(hub):
    b, path, _, sha = start(hub, template=True)
    assert query(hub, {"template": "yes"})["total"] == 0
    args = {"validation_hash": sha, "completeness": "partial", "note": "测试"}
    release = checked(
        hub.post(path + "/releases", json=args, headers=headers(uid(), 2))
    )
    assert wait(hub, release["release_id"])["state"] == "ready"
    stop(b)
    assert query(hub, {"template": "yes"})["total"] == 2
    p, reply = batch(hub, "recycle", note="历史")
    assert p["blocked"] and reply.status_code == 409 and query(hub)["total"] == 4
    req = {"operation": "note", "note": "测试"}
    token = checked(hub.post("catalog/preview", json=req))["token"]
    checked(batch(hub, "note", note="其他用户")[1])
    assert (
        hub.post(
            "catalog/execute", json={**req, "token": token}, headers=headers(uid())
        ).status_code
        == 409
    )


def test_publications_follow_exported_role_and_frozen_review(hub):
    b, original, accepted, _ = start(hub, template=True)
    spec = checked(hub.get(original))["spec"]
    spec.update(name="仅 B 路", roles=["B"])
    draft = checked(hub.post("datasets", json=spec, headers=headers(uid())))
    path = "datasets/" + draft["dataset_id"]
    choice = {"picks": [{"package_id": b.pid, "round_no": 2}]}
    preview = checked(hub.post(path + "/selection-preview", json=choice))
    selection = checked(
        hub.put(
            path + "/selection",
            json={**choice, "preview_hash": preview["preview_hash"]},
            headers=headers(uid(), draft["version"]),
        )
    )

    def publish(version):
        validation = checked(hub.post(path + "/validate", json={}))
        args = {
            "validation_hash": validation["validation_hash"],
            "completeness": "partial",
            "note": "只导出指定角色",
        }
        release = checked(
            hub.post(path + "/releases", json=args, headers=headers(uid(), version))
        )
        assert wait(hub, release["release_id"])["state"] == "ready"
        return release["release_id"]

    first = publish(selection["version"])
    with h5py.File(io.BytesIO(hub.get("releases/" + first + "/file").content)) as f:
        assert list(f["packages/" + b.pid + "/items"]) == [b.items["B"]]
        digest = json.loads(f["processing/calibration"][()])["sha256"]
    scope = {"package_id": b.pid}
    rows = {r["role"]: r for r in query(hub, scope)["items"]}
    assert rows["A"]["template"] == "unknown" and not rows["A"]["publications"]
    assert rows["B"]["template"] == "yes"
    (frozen,) = rows["B"]["publications"]
    assert frozen["template_digest"] == digest
    assert frozen["dataset_id"] == draft["dataset_id"]
    assert frozen["dataset_version"] == selection["version"]
    assert frozen["round_no"] == 2 and frozen["review_id"] == accepted["review_id"]
    request = {"operation": "csv", "filters": {**scope, "template": "yes"}}
    old = checked(hub.post("catalog/preview", json=request))
    assert old["items"] == 1

    spec["name"] = "修订后的名称"
    spec["recipe"]["processing"]["template"] = False
    changed = checked(
        hub.patch(path, json=spec, headers=headers(uid(), selection["version"]))
    )
    second = publish(changed["version"])
    # Same matched Item, but the publication history covered by the preview has changed.
    stale = hub.post("catalog/execute", json={**request, "token": old["token"]})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "SCOPE_CHANGED"
    revised = checked(b.review("rejected", accepted["review_id"]))
    stop(b)
    assert query(hub, scope)["total"] == 2
    for mode in ("mixed", "yes", "no"):
        (row,) = query(hub, {**scope, "template": mode})["items"]
        assert row["id"] == b.items["B"] and row["template"] == "mixed"
    (unpublished,) = query(hub, {**scope, "template": "unknown"})["items"]
    assert unpublished["id"] == b.items["A"]
    assert row["review_revision"] == 2 and row["review_id"] == revised["review_id"]
    latest, previous = row["publications"]
    assert previous == frozen
    assert previous["release_id"] == first and previous["release_revision"] == 1
    assert previous["dataset_name"] == "仅 B 路" and previous["template"] == "yes"
    assert latest["release_id"] == second and latest["release_revision"] == 2
    assert latest["dataset_name"] == spec["name"] and latest["template"] == "no"
    assert latest["template_digest"] is None
    assert latest["review_revision"] == previous["review_revision"] == 1
    assert latest["review_id"] == accepted["review_id"]

    filters = {**scope, "template": "no"}
    space = checked(
        hub.post("catalog/space", json={"filters": filters, "item_id": row["id"]})
    )
    (record,) = [h for point in space["points"] for h in point["history"]]
    assert record["review_id"] == row["review_id"]
    assert (
        space["scope"]["publications"] == record["publications"] == row["publications"]
    )
    preview, reply = batch(hub, "csv", filters=filters)
    csv_data = checked(reply)
    assert csv_data["count"] == preview["items"] == preview["affected"] == 1
    (entry,) = csv.DictReader(io.StringIO(csv_data["csv"].lstrip("\ufeff")))
    assert entry["id"] == row["id"] and entry["template"] == "mixed"
    assert json.loads(entry["publications_json"]) == row["publications"]
