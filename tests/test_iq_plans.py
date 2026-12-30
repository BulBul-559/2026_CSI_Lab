"""T04. IQ plan compilation and persistence on a temporary, unconnected Hub."""

from copy import deepcopy

from test_hub import headers
from test_hub import hub as hub_fixture
from test_layouts import layout, rejected
from test_plans import checked
from test_scene import scene

from csi_lab.store import digest, encode, uid

hub = hub_fixture
PREVIEW = "iq/plans/preview"
PUBLISH = "iq/plans/publish"


def device_ids(hub):
    return [d["device_id"] for d in checked(hub.get("devices"))["items"]]


def make_sites(hub, job, path, prefix):
    return checked(
        hub.post(
            f"{job}/{path}",
            headers=headers(uid()),
            json={
                "items": [
                    {"code": prefix + str(i), "reference": "地面", "xyz_m": [i, 2, 1]}
                    for i in range(2)
                ]
            },
        )
    )["items"]


def lock(hub, job, **override):
    hashes = {
        k: checked(hub.get(f"{job}/{path}"))["layout_hash"]
        for k, path in [("tx_hash", "tx-sites"), ("rx_hash", "locations")]
    }
    return hub.post(
        job + "/lock-layout", json={**hashes, **override}, headers=headers(uid())
    )


def experiment(hub, source="listen"):
    sid = checked(scene(hub))["scene_version_id"]
    job = layout(hub, sid, "IQ", kind="iq", source=source)
    a, b, s = device_ids(hub)
    locs = make_sites(hub, job, "locations", "U")
    plan = {
        "kind": "iq",
        "source": source,
        "center_hz": 2462000000,
        "capture": {"mode": "snapshot", "rounds": 3, "interval": "after_drain"},
        "rx": [
            {
                "role": "R1",
                "device": s,
                "location": locs[0]["location_id"],
                "profile": "s31-iq8-20m-179456",
            }
        ],
        "sync": {"method": "free", "required": "none"},
        "tx_slots": [],
    }
    if source == "scheduled":
        rejected(lock(hub, job), 409, "NO_POINTS")
        sites = make_sites(hub, job, "tx-sites", "B")
        plan["sync"] = {"method": "radio_ref", "leader": a, "required": "same_event"}
        for i, device in enumerate((a, b)):
            plan["tx_slots"].append(
                {
                    "id": f"s{i + 1}",
                    "device": device,
                    "bs": sites[i]["tx_site_id"],
                    "start_us": 2000 + i * 2500,
                    "budget_us": 1000,
                    "frame": "test-he20",
                    "count": 1,
                }
            )
    else:
        rejected(lock(hub, job, tx_hash="stale"), 409, "LAYOUT_CHANGED")
    return {
        "job_version": checked(lock(hub, job))["version"],
        "job_id": job.split("/")[1],
        "plan": plan,
    }


def publish(hub, body):
    expected = checked(hub.post(PREVIEW, json=body))
    opts = {
        "headers": headers(uid(), body["job_version"]),
        "json": {**body, "plan_hash": expected["plan_hash"]},
    }
    result = checked(hub.post(PUBLISH, **opts))
    assert checked(hub.post(PUBLISH, **opts)) == result
    assert result["plan_hash"] == expected["plan_hash"]
    return result


def test_listen_without_bs_and_csi_isolation(hub):
    body = experiment(hub)
    job = "jobs/" + body["job_id"]
    assert not checked(hub.get(job + "/tx-sites"))["items"]
    settings = checked(hub.get(job))
    assert (
        settings["layout_locked"]
        and settings["kind"] == "iq"
        and settings["scope"]["source"] == "listen"
    )
    result = publish(hub, body)
    assert (
        result["markers"] == []
        and result["tx_slots"] == []
        and result["silence"] == "full_session"
    )
    station = checked(hub.get("stations/" + result["station_ids"][0]))
    task = station["task"]
    assert station["tx_sites"] == {} and "tx" not in station
    assert (
        task["kind"] == "iq"
        and task["active_plan_version_id"] == result["plan_version_id"]
    )
    assert all(
        task[k] is None for k in ("tx_device_id", "tx_site_id", "channel", "mode_id")
    )
    assert checked(hub.get(job + "/tasks"))["items"] == [task]
    csi_inputs = {
        "stations": [
            {"rx": [{"role": "R1", "location_id": body["plan"]["rx"][0]["location"]}]}
        ]
    }
    rejected(
        hub.post(job + "/task-preview", json={**csi_inputs, "combinations": []}),
        409,
        "WRONG_KIND",
    )
    rejected(
        hub.post(
            f"tasks/{task['task_id']}/plans",
            headers=headers(uid()),
            json={
                **csi_inputs,
                "base_plan_version_id": result["plan_version_id"],
                "reason": "wrong",
            },
        ),
        409,
        "WRONG_KIND",
    )
    rejected(
        hub.post(
            "sessions/preflight", json={"task_id": task["task_id"], "task_version": 1}
        ),
        409,
        "WRONG_KIND",
    )
    assert (
        checked(hub.get("coverage", params={"task_id": task["task_id"]}))["required"]
        == 1
    )


def test_scheduled_dual_bs_snapshot_and_stale_preview(hub):
    body = experiment(hub, "scheduled")
    locs = checked(hub.get(f"jobs/{body['job_id']}/locations"))["items"]
    body["stations"] = [
        {"rx": [{"role": "R1", "location_id": p["location_id"]}]} for p in locs
    ]
    preview = checked(hub.post(PREVIEW, json=body))
    assert preview == checked(hub.post(PREVIEW, json=body))
    assert preview["stations"] == 2 and preview["rounds"] == 3
    assert preview["bytes_per_round"] == 358912 and preview["total_bytes"] == 6 * 358912
    assert preview["common_window_us"] == 8972 and preview["guard_us"] == 1000
    assert [m["id"] for m in preview["markers"]] == ["A", "V", "B"]
    assert preview["blockers"] and not preview["hardware_verified"]
    assert len(preview["boards"]) == 3 and preview["boards"][0]["roles"] == [
        "reference",
        "tx",
    ]
    with hub.app.state.store.transaction() as cx:
        for table in ("task", "session", "plan_version", "station"):
            assert not cx.execute(f"SELECT 1 FROM {table}").fetchone()
    body["plan"]["tx_slots"][1]["start_us"] += 100
    stale = {**body, "plan_hash": preview["plan_hash"]}
    rejected(hub.post(PUBLISH, json=stale, headers=headers(uid())), 409, "PLAN_CHANGED")
    result = publish(hub, body)
    task = checked(hub.get("tasks/" + result["task_id"]))
    assert [s["id"] for s in task["radio"]["tx_slots"]] == ["s1", "s2"]
    (version,) = checked(hub.get(f"tasks/{task['task_id']}/plans"))["items"]
    snapshot = version["inputs"]
    assert (
        version["state"] == "published"
        and version["preview_hash"] == result["plan_hash"]
    )
    assert snapshot.pop("plan_hash") == digest(encode(snapshot)) == result["plan_hash"]
    assert len(result["station_ids"]) == 2
    for sid in result["station_ids"]:
        station = checked(hub.get(f"stations/{sid}"))
        assert len(station["tx_sites"]) == 2 and len(station["rx"]) == 1
    rejected(hub.post(PREVIEW, json=body), 409, "PLAN_CHANGED")
    body["job_version"] += 1
    duplicate = {
        **body,
        "plan_hash": checked(hub.post(PREVIEW, json=body))["plan_hash"],
    }
    rejected(
        hub.post(PUBLISH, json=duplicate, headers=headers(uid())), 409, "DUPLICATE_TASK"
    )


def test_tx_budgets_and_role_mismatches(hub):
    body = experiment(hub, "scheduled")
    for change, code in [
        ({"start_us": 2900}, "IQ_SLOT_OVERLAP"),
        ({"start_us": 3100, "budget_us": 500}, "IQ_MARKER_CONFLICT"),
        ({"start_us": 7500}, "IQ_SLOT_WINDOW"),
        ({"start_us": 4000, "jitter_us": 1}, "IQ_MARKER_CONFLICT"),
        ({"count": 3, "spacing_us": 500}, "IQ_SLOT_LENGTH"),
        ({"frame": "raw"}, "IQ_FRAME"),
        ({"bs": uid()}, "BAD_TX"),
        ({"device": body["plan"]["rx"][0]["device"]}, "IQ_ROLE_CONFLICT"),
        ({"id": "s1"}, "IQ_SLOT_DUPLICATE"),
    ]:
        bad = deepcopy(body)
        bad["plan"]["tx_slots"][1].update(change)
        rejected(hub.post(PREVIEW, json=bad), 422, code)
    body["plan"]["tx_slots"] = []
    rejected(hub.post(PREVIEW, json=body), 422, "IQ_NO_TX")


def test_strict_listen_and_frequency_boundaries(hub):
    body = experiment(hub)
    plan = body["plan"]
    a, b, _ = device_ids(hub)
    for change, code in [
        ({"center_hz": 5785000000}, "IQ_DEVICE"),
        ({"control_path": "wireless", "bridge": a}, "IQ_SILENCE"),
        ({"data_path": "wireless", "bridge": b}, "IQ_SILENCE"),
        (
            {"sync": {"method": "radio_ref", "leader": a, "required": "trigger"}},
            "IQ_SILENCE",
        ),
        ({"sync": {"method": "free", "required": "same_event"}}, "IQ_SYNC"),
        ({"rx": [{**plan["rx"][0], "device": a}]}, "IQ_PROFILE_UNSUPPORTED"),
        ({"rx": [{**plan["rx"][0], "profile": "unknown"}]}, "IQ_PROFILE_UNSUPPORTED"),
        ({"rx": [{**plan["rx"][0], "location": uid()}]}, "BAD_SITE"),
        ({"capture": {"interval": "strict", "interval_us": 1000}}, "IQ_INTERVAL"),
        ({"capture": {"storage_limit_bytes": 100}}, "IQ_STORAGE"),
    ]:
        rejected(
            hub.post(PREVIEW, json={**body, "plan": {**plan, **change}}), 422, code
        )
    extra = {
        "device": b,
        "location": plan["rx"][0]["location"],
        "role": "R2",
        "profile": "c5-iq8-20m-179456",
    }
    plan["rx"][0]["profile"] = "s31-iq8-20m-8257536"
    plan["rx"].append(extra)
    plan["frequencies_hz"] = [2462000000, 2412000000, 2437000000]
    report = checked(hub.post(PREVIEW, json=body))
    assert report["bytes_per_round"] == 2 * (179456 + 8257536)
    assert report["common_window_us"] == 8972
    plan.update(
        silence="window",
        sync={"method": "radio_ref", "leader": a, "required": "trigger"},
        data_path="wireless",
        bridge=a,
    )
    assert not publish(hub, body)["markers"]


def test_non_iq_layout_rules_preserved(hub):
    sid = checked(scene(hub))["scene_version_id"]
    for settings in ({"kind": "iq"}, {"source": "listen"}):
        rejected(
            hub.post(
                f"scenes/{sid}/layouts",
                headers=headers(uid()),
                json={"name": "unknown", **settings},
            ),
            422,
            "BAD_SOURCE",
        )
    job = layout(hub, sid, "old-client")
    assert checked(hub.get(job))["kind"] == "csi"
    make_sites(hub, job, "locations", "UE")
    rejected(lock(hub, job), 409, "NO_POINTS")
    profiles = checked(hub.get("iq/profiles"))
    assert len(profiles["items"]) == 3 and profiles["frames"] == ["test-he20"]
