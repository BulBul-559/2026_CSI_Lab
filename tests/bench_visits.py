"""Q01 synthetic 17x6 end to end. Run explicitly with pytest tests/bench_visits.py -s."""

from test_joint import (
    begin,
    checked,
    hub_fixture,
    post,
    ready,
    save,
    selection,
    simulate,
    six,
    wait_review,
)

hub = hub_fixture


def test_full_queue(hub):
    with simulate(hub.app.state.store):
        ready(hub)
        root, scope = six(hub)
        scope.update(gaps_only=True, review="visit")
        path = save(hub, root, scope)
        seen = set()
        for i in range(17):
            q = checked(hub.get(path))
            assert q["next_visit_id"] == q["visits"][i]["visit_id"]
            token = begin(hub, path, q)
            state = wait_review(hub, path, token)
            visit = state["visits"][i]
            assert state["pending"] == 6
            assert all(
                l["attempts"] == 1 and l["matched"] >= 100 for l in visit["lines"]
            )
            seen.update(l["package_id"] for l in visit["lines"])
            body = selection(hub, visit, token)
            if i == 16:
                body["selected"][-1].update(decision="rejected", reason="模拟缺口")
            checked(post(hub, path + "/reviews", body, state["version"]))
            print("Reviewed", i + 1, len(seen), flush=True)
        assert len(seen) == 102
        assert checked(hub.get(path))["accepted"] == 101
        gap = checked(hub.post(root + "/preview", json=scope))
        assert (
            gap["groups"] == 1
            and gap["visits"][0]["lines"][0]["station_id"]
            == visit["lines"][-1]["station_id"]
        )
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        v = q["visits"][-1]
        assert [l["attempts"] for l in v["lines"]] == [1] * 5 + [2]
        checked(post(hub, path + "/reviews", selection(hub, v, token), q["version"]))
        final = checked(hub.get(path))
        assert final["state"] == "completed" and final["accepted"] == 102
        assert len(checked(hub.get(path + "/attempts"))["items"]) == 103
        assert checked(hub.post(root + "/preview", json=scope))["groups"] == 0
