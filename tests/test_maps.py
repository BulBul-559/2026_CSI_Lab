from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_recording import Bench

hub = hub_fixture


def test_station_map_and_incremental_status(hub):
    bench = Bench(hub)
    url = f"plans/{bench.plan}/map"
    layout = checked(hub.get(url))
    assert layout["active"] and layout["progress"] == {}
    assert layout["tx"]["xyz_m"] == [0, 1, 1]
    assert layout["scene"]["scene_version_id"]
    stations = layout["stations"]
    assert [s["ordinal"] for s in stations] == list(range(1, 13))
    assert stations[0]["station_id"] == bench.station
    assert [r["role"] for r in stations[0]["rx"]] == ["A", "B"]
    assert [r["xyz_m"] for r in stations[-1]["rx"]] == [[0, 1, 1], [12, 1, 1]]
    cursor = layout["cursor"]

    def status():
        nonlocal cursor
        patch = checked(hub.get(url, params={"after": cursor}))
        assert "stations" not in patch
        assert patch["cursor"] > cursor
        cursor = patch["cursor"]
        return patch["progress"]

    assert checked(hub.get(url, params={"after": cursor})) == {"cursor": cursor}
    second = stations[1]["station_id"]
    checked(
        hub.post(
            f"stations/{second}/skip",
            headers=headers("skip"),
            json={"plan_version_id": bench.plan, "reason": "test"},
        )
    )
    assert status() == {"2": "skipped"}
    for decision in ("rejected", "accepted", "rejected"):
        bench.start()
        assert status()["1"] == "running"
        bench.trigger()
        assert status()["1"] == "running"
        for role in "AB":
            bench.push(role)
            bench.end(role)
        bench.drain()
        assert status()["1"] == (
            "accepted" if bench.stats()["completed"] else "pending"
        )
        checked(bench.review(decision))
        assert status()["1"] == ("accepted" if bench.stats()["completed"] else "retry")
