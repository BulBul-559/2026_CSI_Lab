"""Published station membership, pagination, and read-only resume links."""

from test_hub import hub as hub_fixture
from test_joint import post, save, six
from test_plans import checked

hub = hub_fixture


def test_matrix_counts_and_reminder(hub):
    empty = checked(hub.get("overview"))
    assert empty["summary"]["required"] == 0 and empty["reminder"] is None
    root, scope = six(hub)
    url = root.removesuffix("queues") + "coverage"
    matrix = checked(hub.get(url + "?limit=2"))
    assert matrix["scope"] == {
        "row_count": 17,
        "placements": 17,
        "complete_placements": 0,
        "units": 102,
        "complete_units": 0,
        "gaps": 102,
    }
    assert len(matrix["rows"]) == 2 and len(matrix["rows"][0]["cells"]) == 6
    next_page = checked(hub.get(url + "?limit=2&offset=2"))
    assert next_page["rows"][0]["row_key"] != matrix["rows"][0]["row_key"]
    task = scope["task_ids"][0]
    station = matrix["rows"][0]["cells"][task]
    only = checked(hub.get(url + "?task_id=" + task + "&state=unvisited"))
    assert only["scope"]["units"] == 17 and only["all"]["required"] == 102
    assert checked(hub.get("overview"))["reminder"]["action"] == "station"
    path = save(hub, root, scope)
    dash = checked(hub.get("overview"))
    assert dash["summary"] == matrix["all"]
    assert dash["storage"]["free"] and dash["today"]["groups"] == 0
    hint = dash["reminder"]
    assert hint["action"] == "queue" and hint["queue_id"] == path.split("/")[1]
    checked(post(hub, "overview/hide", {"id": hint["id"]}))
    assert checked(hub.get("overview"))["reminder"] is None
    assert not checked(hub.get(path))["held"]
    assert checked(hub.get(url + "?state=completed"))["rows"] == []
    assert station["ordinal"] == 1


def test_matrix_pages_repeated_layouts(hub):
    # No raw signal is required to render ten thousand repeated placements.
    from csi_lab.store import uid

    root, scope = six(hub, points=1, n=1)
    task = scope["task_ids"][0]
    with hub.app.state.store.transaction(True) as cx:
        version, original = cx.execute(
            "SELECT plan_version_id,station_id FROM plan_station"
        ).fetchone()
        ids = [uid() for _ in range(9999)]
        cx.executemany(
            "INSERT INTO station(station_id,task_id,created_at,updated_at) VALUES (?,?,1,1)",
            ((i, task) for i in ids),
        )
        cx.executemany(
            "INSERT INTO plan_station VALUES (?,?,?,1,'')",
            ((version, i, n) for n, i in enumerate(ids, 2)),
        )
        cx.executemany(
            """INSERT INTO station_rx SELECT plan_version_id,?,role,location_id,orientation,note
             FROM station_rx WHERE plan_version_id=? AND station_id=?""",
            ((i, version, original) for i in ids),
        )
    page = checked(
        hub.get(root.removesuffix("queues") + "coverage?offset=9996&limit=24")
    )
    assert page["scope"]["placements"] == page["all"]["required"] == 10000
    assert [r["cells"][task]["ordinal"] for r in page["rows"]] == [
        9997,
        9998,
        9999,
        10000,
    ]


def test_success_survives_repeat_and_pending_is_visible(hub):
    from test_recording import Bench

    b = Bench(hub)
    job = checked(hub.get("stations/" + b.station))["task"]["job_id"]
    url = f"jobs/{job}/coverage?task_id=" + b.task
    for phase in ("accepted", "rejected", "accepted"):
        b.start()
        run = checked(hub.get("overview"))["active"]
        assert run["station_id"] == b.station
        current = checked(hub.get(url + "&state=busy"))
        assert current["scope"]["row_count"] == 1 and current["scope"]["gaps"] == 11
        b.trigger()
        for role in "AB":
            b.push(role)
            b.end(role)
        b.drain()
        waiting = checked(hub.get(url + "&state=pending_review"))
        cell = waiting["rows"][0]["cells"][b.task]
        assert cell["reviews"] == 1 and cell["latest_id"] == b.pid
        overview = checked(hub.get("overview"))
        assert overview["summary"]["pending_packages"] == 1
        assert overview["reminder"]["action"] == "review"
        if cell["passed"]:
            assert (
                cell["state"] == "completed" and waiting["all"]["pending_review"] == 0
            )
        else:
            assert cell["state"] == "pending_review"
        checked(b.review(phase))
        matrix = checked(hub.get(url + "&state=completed"))
        assert matrix["scope"]["complete_units"] == 1 and matrix["scope"]["gaps"] == 11
        assert matrix["rows"][0]["cells"][b.task]["latest_status"] == phase
    d = checked(hub.get("overview"))
    assert d["today"]["pairs"] == 300 and d["today"]["groups"] == 3
    assert d["summary"]["completed"] == 1 and d["summary"]["pending_packages"] == 0
    assert (
        d["reminder"]["action"] == "station"
        and d["reminder"]["station_id"] != b.station
    )
