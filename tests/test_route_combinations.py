"""Q02 route selection on published stations in an isolated, in-process Hub."""

from test_hub import hub as hub_fixture
from test_joint import post, save, six
from test_plans import checked
from test_recording import Bench

hub = hub_fixture


def pages(hub, plan, limit):
    result = []
    cursor = 0
    while True:
        page = checked(
            hub.get(
                f"plans/{plan}/stations",
                params={"cursor": cursor, "limit": limit},
            )
        )
        result.extend(page["items"])
        if not page["has_more"]:
            return result
        assert page["next_cursor"] == cursor + limit
        cursor = page["next_cursor"]


def preview(hub, root, scope, **options):
    return checked(hub.post(root + "/preview", json={**scope, **options}))


def rows(plan, field="station_id"):
    return [[line[field] for line in v["lines"]] for v in plan["visits"]]


def test_gap_filter_across_orders_and_transmitters(hub):
    b = Bench(hub)
    job = checked(hub.get("tasks/" + b.task))["job_id"]
    root = f"jobs/{job}/queues"
    tasks = checked(hub.get(f"jobs/{job}/tasks"))["items"]
    stations = {t["task_id"]: pages(hub, t["active_plan_version_id"], 5) for t in tasks}
    ids = [s["station_id"] for group in stations.values() for s in group]
    assert len(ids) == len(set(ids)) == 48
    radio = tasks[0]["radio"]
    fixed, moving = radio["rx"]
    scope = {
        "task_ids": list(stations),
        "station_ids": ids,
        "setup_note": "同一位置各信道的安装方向相同",
        "start_m": {
            radio["tx_device_id"]: [0, 1, 1],
            fixed["device_id"]: [0, 1, 1],
            moving["device_id"]: [1, 1, 1],
        },
    }
    first = [s["station_id"] for s in stations[b.task]]
    accepted, rejected, skipped, pending = first[0], first[5], first[6], first[-1]
    checked(
        post(
            hub,
            f"stations/{skipped}/skip",
            {"plan_version_id": b.plan, "reason": "遮挡"},
        )
    )

    # Exercise the real station history: one passed, one retry, one active
    # then pending. All three belong to different pages of the same task.
    packages = {}
    for station, decision in [
        (accepted, "accepted"),
        (rejected, "rejected"),
        (pending, None),
    ]:
        b.station = station
        b.path = f"stations/{station}/"
        b.req.pop("previous_package_id", None)
        b.start()
        if station == pending:
            active = preview(hub, root, scope)
            assert active["excluded"] == {"active": 1, "accepted": 1, "skipped": 1}
            assert all(station not in visit for visit in rows(active))
        b.trigger()
        for role in "AB":
            b.push(role)
            b.end(role)
        b.drain()
        packages[station] = b.pid
        if decision:
            checked(b.review(decision))

    stale = post(hub, root, {"scope": scope, "preview_hash": active["preview_hash"]})
    assert (
        stale.status_code == 409 and stale.json()["error"]["code"] == "PREVIEW_CHANGED"
    )

    for gaps in (True, False):
        omitted = {pending, skipped}
        reasons = {"pending": 1, "skipped": 1}
        if gaps:
            omitted.add(accepted)
            reasons["accepted"] = 1
        expected = [sid for sid in ids if sid not in omitted]
        custom = None
        for order in ("task", "rx", "tx", "shortest", "custom"):
            plan = preview(
                hub,
                root,
                scope,
                gaps_only=gaps,
                order=order,
                custom=custom if order == "custom" else None,
            )
            visits = plan["visits"]
            lines = [line for v in visits for line in v["lines"]]
            actual = [line["station_id"] for line in lines]
            assert plan["excluded"] == reasons and plan["groups"] == len(expected)
            assert sorted(actual) == sorted(expected)
            assert len(visits) == (len(expected) if order == "task" else 24)
            for v in visits:
                tx, _, rx = v["setup"]["points"]
                for line in v["lines"]:
                    task = line["task_id"]
                    source = stations[task][line["station_no"] - 1]
                    assert source["station_id"] == line["station_id"]
                    assert line["baseline_package"] == packages.get(line["station_id"])
                    assert plan["plans"][task]["tx_site_id"] == tx["point_id"]
                    assert source["rx"][1]["location_id"] == rx["point_id"]
            if order == "task":
                assert actual == expected
            elif order in ("rx", "tx"):
                position = 2 if order == "rx" else 0
                keys = [v["setup"]["points"][position]["code"] for v in visits]
                assert keys == sorted(keys)
                custom = [group[::-1] for group in rows(plan)[::-1]]
            elif order == "shortest":
                # Two Tx sites a metre apart and twelve Rx sites at one-metre intervals.
                # The route can cover all 24 placements in 23 one-metre moves.
                assert plan["distance_m"] == 23
            elif order == "custom":
                assert rows(plan) == custom


def test_orientation_crossing_page_boundary_and_manual_reorder(hub):
    root, scope = six(hub, points=52, n=2)
    ids = []
    for i, task in enumerate(scope["task_ids"]):
        url = "tasks/" + task
        base = checked(hub.get(url))
        plan = base["active_plan_version_id"]
        stations = pages(hub, plan, 50)
        assert len(stations) == 52
        ids.append([s["station_id"] for s in stations])
        visits = [
            {
                "station_id": s["station_id"],
                "rx": [
                    {"role": p["role"], "location_id": p["location_id"]}
                    for p in s["rx"]
                ],
            }
            for s in stations
        ]
        # Last row of page one agrees. First row of page two differs only
        # in the mobile receiver's orientation, despite a shared setup note.
        visits[49]["rx"][1]["orientation"] = {"forward": [1, 0, 0]}
        visits[50]["rx"][1]["orientation"] = {"forward": [1 - i, i, 0]}
        if i:
            visits[51]["required"] = False
        draft = checked(
            post(
                hub,
                url + "/plans",
                {
                    "stations": visits,
                    "base_plan_version_id": plan,
                    "reason": "核实接收方向",
                },
                base["version"],
            )
        )
        change = {
            k: draft[k]
            for k in ("base_plan_version_id", "plan_version_id", "preview_hash")
        }
        checked(post(hub, url + "/publish-plan", change, draft["version"]))
    expected = [list(group) for group in zip(ids[0][:50], ids[1][:50], strict=True)]
    expected += [[ids[0][50]], [ids[1][50]], [ids[0][51]]]
    snap = preview(hub, root, scope)
    assert snap["excluded"] == {"optional": 1}
    assert snap["groups"] == 103 and rows(snap) == expected
    all_stations = preview(hub, root, scope, gaps_only=False)
    assert all_stations["groups"] == 104
    assert rows(all_stations) == expected[:-1] + [[ids[0][51], ids[1][51]]]
    boundary = [sid for group in ids for sid in group[49:]]
    partial = preview(hub, root, scope, station_ids=boundary)
    assert rows(partial) == expected[49:] and partial["excluded"] == {"optional": 1}

    path = save(hub, root, scope)
    q = checked(hub.get(path))
    order = rows(q, "line_id")
    invalid = [group.copy() for group in order]
    invalid[49][1], invalid[50][0] = invalid[50][0], invalid[49][1]
    assert (
        post(hub, path + "/reorder", {"visits": invalid}, q["version"]).status_code
        == 409
    )
    assert rows(checked(hub.get(path)), "line_id") == order
    reverse = [group[::-1] for group in order[::-1]]
    checked(post(hub, path + "/reorder", {"visits": reverse}, q["version"]))
    assert (
        post(hub, path + "/reorder", {"visits": order}, q["version"]).status_code == 412
    )
    after = checked(hub.get(path))
    assert after["order"] == "custom" and rows(after, "line_id") == reverse
    assert rows(after) == [group[::-1] for group in expected[::-1]]
