import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_scene import scene

hub = hub_fixture


def checked(resp):
    assert resp.is_success, resp.text
    return resp.json()


def setup_job(hub, cache=False):
    sid = checked(scene(hub))["scene_version_id"]
    base = f"scenes/{sid}/"

    def points(count, route, kind):
        entries = [
            {"code": str(i), "xyz_m": [i, 1, 1], "reference": "base"}
            for i in range(count)
        ]
        saved = checked(
            hub.post(base + route, headers=headers(route), json={"items": entries})
        )
        return [v[kind + "_id"] for v in saved["items"]]

    tx = points(2, "tx-sites", "tx_site")
    loc = points(13, "locations", "location")
    a, b, s = [i["device_id"] for i in hub.get("devices").json()["items"]]
    dev = {
        "tx_device_id": s,
        "rx": [
            {"role": "A", "device_id": a, "movement": "fixed", "purpose": "reference"},
            {"role": "B", "device_id": b, "path": "cache" if cache else "usb"},
        ],
    }
    job = checked(
        hub.post(
            base + "jobs",
            headers=headers("job"),
            json={
                "name": "T",
                "tx_site_ids": tx,
                "radio_options": [{"channel": c, "mode_id": 4} for c in (1, 11, 157)],
                "device_sets": [dev],
            },
        )
    )
    visits = [
        {"rx": [{"role": "A", "location_id": loc[0]}, {"role": "B", "location_id": i}]}
        for i in loc[1:]
    ]
    return job, {
        "stations": visits,
        "combinations": ["0.0.0", "1.0.0", "0.1.0", "1.1.0"],
    }


def publish(hub, plan):
    return hub.post(
        "tasks/" + plan["task_id"] + "/publish-plan",
        json={
            name: plan[name]
            for name in ("plan_version_id", "base_plan_version_id", "preview_hash")
        },
        headers=headers("publish" + plan["task_id"], plan["version"]),
    )


def create_plans(hub):
    job, args = setup_job(hub)
    root = "jobs/" + job["job_id"] + "/"
    plan = checked(hub.post(root + "task-preview", json=args))
    assert (
        plan["tasks"],
        plan["stations"],
        plan["packages"],
        plan["items"],
        plan["events"],
    ) == (4, 48, 48, 96, 4800)
    assert plan["matrix"][2]["error"]["code"] == "UNSUPPORTED_PHY"
    args["preview_hash"] = plan["preview_hash"]
    items = checked(hub.post(root + "tasks", json=args, headers=headers("expand")))[
        "items"
    ]
    for item in items:
        checked(publish(hub, item))
    return job, items


def test_matrix(hub):
    job, items = create_plans(hub)
    stats = hub.get("coverage", params={"job_id": job["job_id"]}).json()
    assert stats == {
        "required": 48,
        "skipped": 0,
        "unvisited": 48,
        "completed": 0,
        "pending_review": 0,
        "retry": 0,
    }
    plan = items[0]["plan_version_id"]
    root = f"plans/{plan}/stations"
    assert len(hub.get(root + ".csv").content.decode("utf-8-sig").splitlines()) == 25
    page = checked(hub.get(root, params={"limit": 5}))
    assert len(page["items"]) == page["next_cursor"] == 5
    visit = page["items"][0]
    key = visit["station_id"]
    action = {"plan_version_id": plan, "reason": "遮挡"}
    checked(hub.post(f"stations/{key}/skip", json=action, headers=headers("skip")))
    assert hub.get("coverage", params={"job_id": job["job_id"]}).json()["skipped"] == 1
    assert (
        hub.post(
            f"stations/{key}/resume", json=action, headers=headers("stale")
        ).status_code
        == 412
    )
    checked(
        hub.post(f"stations/{key}/resume", json=action, headers=headers("resume", 2))
    )


def test_revise(hub):
    _, items = create_plans(hub)
    item = items[0]
    root = "tasks/" + item["task_id"] + "/"
    old = item["plan_version_id"]
    original = checked(hub.get(f"plans/{old}/stations"))["items"]
    v = original[0]
    data = {
        "base_plan_version_id": old,
        "reason": "调整路线",
        "stations": [
            {
                "station_id": v["station_id"],
                "rx": [
                    {"role": p["role"], "location_id": p["location_id"]}
                    for p in v["rx"]
                ],
            }
        ],
    }
    draft = checked(hub.post(root + "plans", headers=headers("draft", 2), json=data))
    cmd = {
        k: draft[k] for k in ("plan_version_id", "preview_hash", "base_plan_version_id")
    }
    assert (
        hub.post(
            root + "publish-plan", json=cmd, headers=headers("stale", 2)
        ).status_code
        == 412
    )
    checked(hub.post(root + "publish-plan", json=cmd, headers=headers("update", 3)))
    assert len(checked(hub.get(f"plans/{old}/stations"))["items"]) == 12
    assert (
        hub.get("coverage", params={"task_id": item["task_id"]}).json()["required"] == 1
    )


@pytest.mark.parametrize(
    "issue,error",
    [
        ("limit", "CAPACITY_EXCEEDED"),
        ("fixed", "FIXED_MOVED"),
        ("missing", "BAD_ROLES"),
    ],
)
def test_validation(hub, issue, error):
    job, args = setup_job(hub, True)
    if issue == "limit":
        args["capture"] = {"target_count": 1025}
    elif issue == "fixed":
        args["stations"][1]["rx"][0]["location_id"] = args["stations"][1]["rx"][1][
            "location_id"
        ]
    else:
        args["stations"][-1]["rx"].pop()
    root = "jobs/" + job["job_id"] + "/"
    result = checked(hub.post(root + "task-preview", json=args))
    assert result["matrix"][0]["error"]["code"] == error
    args["preview_hash"] = result["preview_hash"]
    assert (
        hub.post(root + "tasks", json=args, headers=headers("bad")).status_code == 422
    )
    assert hub.get(root + "tasks").json()["items"] == []
