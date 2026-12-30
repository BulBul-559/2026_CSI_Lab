"""T15: one read-only entry per current IQ configuration; no implicit action."""

from test_hub import client, headers
from test_hub import hub as hub_fixture
from test_iq_capture import lab as lab_fixture
from test_iq_plans import experiment, publish
from test_iq_record_visits import Visit
from test_iq_recording import Trial
from test_layouts import layout, rejected
from test_plans import checked
from test_scene import scene

from csi_lab import objects
from csi_lab.store import uid

hub = hub_fixture
lab = lab_fixture


def test_queue_access_and_limits(hub):
    sid = checked(scene(hub))["scene_version_id"]
    job = layout(hub, sid, "CSI")
    url = "iq/" + job + "/queue"
    assert client(hub.app).get(url).status_code == 401
    rejected(hub.get(url), 409, "WRONG_KIND")
    for params in [{"limit": 101}, {"offset": -1}, {"scope": "run"}]:
        assert hub.get(url, params=params).status_code == 422


def test_queue_only_counts_latest_after_retake_and_never_probes(hub, lab, monkeypatch):
    v = Visit(hub, lab)
    other = v.add(4, other=True)

    def load(**params):
        return checked(hub.get("iq/" + v.job + "/queue", params=params))

    begin = load()
    assert begin["counts"] == {"all": 4, "remaining": 4}
    assert [r["station_id"] for r in begin["items"]] == [*v.ids, other]
    assert begin["items"][-1]["points"] == "U1"
    assert all(x["state"] == "unstarted" for x in begin["items"])
    listing = f"iq/plans/{begin['items'][0]['plan_version_id']}/stations"
    rejected(hub.get(listing, params={"station_id": other}), 409, "PLAN_CHANGED")
    assert not lab.commands
    checked(v.start(v.options()))
    assert v.finish()["waiting_review"] == v.ids
    assert (
        load(scope="pending_review", limit=1, offset=1)["items"][0]["station_id"]
        == v.ids[1]
    )
    for n in range(3):
        v.review(n, "accepted" if n == 1 else "rejected")
    before = load(scope="rejected")
    assert [r["station_id"] for r in before["items"]] == v.ids[::2]
    assert before["counts"] == {"all": 4, "remaining": 1, "rejected": 2, "accepted": 1}
    checked(v.start(v.options("rejected")))
    v.finish()

    def fail(*_):
        raise AssertionError("queue read must not open raw files")

    monkeypatch.setattr(objects, "load", fail)
    calls = list(lab.commands)
    after = load(scope="pending_review")
    assert after["counts"] == {
        "all": 4,
        "remaining": 1,
        "accepted": 1,
        "pending_review": 2,
    }
    assert [r["station_id"] for r in after["items"]] == v.ids[::2]
    assert {r["run_id"] for r in after["items"]}.isdisjoint(
        r["run_id"] for r in before["items"]
    )
    assert load(scope="rejected", offset=1)["items"] == []
    assert load(scope="accepted", offset=8)["offset"] == 0
    assert calls == lab.commands


def test_queue_groups_inflight_states_and_failed_capture(hub):
    trial = Trial(hub)
    point = checked(hub.get(trial.stations))["items"][0]
    task = checked(hub.get("tasks/" + point["task_id"]))
    url = f"iq/jobs/{task['job_id']}/queue"
    trial.adapter.fault = "stop"
    run = checked(trial.start())["run_id"]
    assert trial.adapter.armed.wait(4)
    try:
        live = checked(hub.get(url, params={"scope": "active"}))
        assert live["total"] == 1 and live["items"][0]["run_id"] == run
        assert live["items"][0]["state"] == "recording"
    finally:
        state = checked(hub.get("iq/runs/" + run))
        checked(
            hub.post(
                "iq/runs/" + run + "/stop",
                json={},
                headers=headers(uid(), state["version"]),
            )
        )
    trial.result("iq/runs/" + run)
    page = checked(hub.get(url, params={"scope": "remaining"}))
    assert page["total"] == 1 and page["items"][0]["state"] in (
        "incomplete",
        "interrupted",
    )


def test_repeated_positions_keep_distinct_ids_and_schedule_binding(hub):
    body = experiment(hub, "scheduled")
    loc = body["plan"]["rx"][0]["location"]
    body["stations"] = [{"rx": [{"role": "R1", "location_id": loc}]} for _ in range(3)]
    out = publish(hub, body)
    path = f"iq/jobs/{body['job_id']}/queue"
    page = checked(hub.get(path, params={"limit": 1, "offset": 1}))
    assert page["total"] == 3
    row = page["items"][0]
    assert row["station_id"] == out["station_ids"][1] and row["ordinal"] == 2
    assert row["source"] == "scheduled" and row["points"] == "U0"
    assert "snapshot" not in row and "radio" not in row
    listing = f"iq/plans/{row['plan_version_id']}/stations"
    select = checked(hub.get(listing, params={"station_id": row["station_id"]}))
    assert len(select["items"]) == 1 and select["items"][0]["ordinal"] == 2
    assert not select["available"] and select["reason"]
    assert hub.get(listing, params={"station_id": uid()}).status_code == 404
    station_url = "stations/" + row["station_id"]
    reason = {"plan_version_id": row["plan_version_id"], "reason": "此处有遮挡"}
    skipped = checked(
        hub.post(station_url + "/skip", headers=headers(uid()), json=reason)
    )
    group = checked(hub.get(path, params={"scope": "skipped"}))
    assert group["counts"] == {"all": 3, "remaining": 2, "skipped": 1}
    assert [s["station_id"] for s in group["items"]] == [row["station_id"]]
    checked(
        hub.post(
            station_url + "/resume",
            headers=headers(uid(), skipped["version"]),
            json=reason,
        )
    )
    assert checked(hub.get(path))["counts"] == {"all": 3, "remaining": 3}
