import csv
import io

from test_hub import headers
from test_hub import hub as fixture
from test_management import stop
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
