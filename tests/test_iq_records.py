"""Read-only browsing of IQ history independent of device and object access."""

from test_hub import client, headers
from test_hub import hub as hub_fixture
from test_iq_record_visits import Visit
from test_iq_recording import Trial
from test_plans import checked

from csi_lab import objects
from csi_lab.store import uid

hub = hub_fixture


def test_catalog_requires_session_and_bounds(hub):
    assert client(hub.app).get("iq/records").status_code == 401
    result = checked(hub.get("iq/records"))
    assert result == {
        "items": [],
        "total": 0,
        "filters": {"projects": [], "jobs": [], "tasks": []},
    }
    for data in (
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"status": "saved"},
        {"q": "a" * 161},
    ):
        assert hub.get("iq/records", params=data).status_code == 422


def test_record_history_filters_and_paging_do_not_open_assets(hub, monkeypatch):
    t = Trial(hub)
    first = t.result("iq/runs/" + checked(t.start())["run_id"])
    checked(
        hub.post(
            "iq/runs/" + first["run_id"] + "/review",
            headers=headers(uid(), first["version"]),
            json={"decision": "rejected", "note": "附近有干扰"},
        )
    )
    second = t.result("iq/runs/" + checked(t.start())["run_id"])
    assert second["state"] == "pending_review"

    def unexpected(*_):
        raise AssertionError("List must not touch the IQ8 files")

    monkeypatch.setattr(objects, "load", unexpected)
    t.service.adapter = None

    def get(**params):
        return checked(hub.get("iq/records", params=params))

    result = get(limit=1)
    assert result["total"] == 2 and len(result["items"]) == 1
    row = result["items"][0]
    assert row["run_id"] == second["run_id"] and row["location_code"] == "U0"
    assert row["valid_rounds"] == row["rounds"] == 3 and row["order_verified"] is False
    assert not {
        "snapshot",
        "segments",
        "metadata",
        "reviews",
        "preflight",
    }.intersection(row)
    for level in ("project", "job", "task"):
        col = level + "_id"
        assert result["filters"][level + "s"] == [
            {"id": row[col], "name": row[level + "_name"]}
        ]
        assert get(**{col: row[col]})["total"] == 2
        assert get(**{col: "other"})["total"] == 0
    assert get(q="u0", status="pending_review")["total"] == 1
    page = get(offset=1)
    assert page["total"] == 2 and page["items"][0]["run_id"] == first["run_id"]
    assert get(status="rejected", q="有干扰")["items"] == page["items"]
    assert get(q=first["package_id"])["items"] == page["items"]
    assert get(q="' OR 1=1 --")["total"] == 0
    assert get(status="accepted")["total"] == 0


def test_distinct_tasks_and_interrupted_rounds(hub):
    v = Visit(hub)
    checked(v.start(v.options(mode="manual")))
    v.finish()
    v.review(0, "accepted")
    v.service.adapter.fault = "crc"
    checked(v.start(v.options(mode="manual")))
    v.finish()
    result = checked(hub.get("iq/records"))
    assert len(result["filters"]["tasks"]) == 2
    row = result["items"][0]
    assert row["state"] == "incomplete" and row["valid_rounds"] == 1
    query = {
        "project_id": row["project_id"],
        "job_id": row["job_id"],
        "task_id": row["task_id"],
    }
    assert checked(hub.get("iq/records", params=query))["items"] == [row]
    assert (
        checked(hub.get("iq/records", params={**query, "status": "accepted"}))["total"]
        == 0
    )
