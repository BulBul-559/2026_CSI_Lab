"""One confirmed arrival can replay multiple gaps, never a fresh rejection."""

from test_hub import hub as hub_fixture
from test_joint import begin, post, ready, save, selection, six, wait_review
from test_plans import checked

from web.tests.simulator import simulate

hub = hub_fixture


def review(c, path, queue, token, rejected=()):
    data = selection(c, queue["visits"][0], token)
    for i in rejected:
        data["selected"][i].update(decision="rejected", reason="复核异常")
    checked(post(c, path + "/reviews", data, queue["version"]))
    return checked(c.get(path))


def test_batch_replays_only_confirmed_gaps_in_order(hub):
    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=2, n=3)
        path = save(hub, base, {**scope, "review": "visit"})
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        first, middle, last = q["visits"][0]["lines"]
        q = review(hub, path, q, token, (0, 2))
        assert not q["held"] and q["state"] == "paused"
        retries = [first, last]
        ids = [l["line_id"] for l in retries]
        assert [
            l["line_id"] for l in checked(hub.get(path + "/inspect"))["lines"]
        ] == ids

        token = begin(hub, path, q)
        q = wait_review(hub, path, token)
        lines = q["visits"][0]["lines"]
        assert q["pending"] == 2 and q["accepted"] == 1
        assert [l["attempts"] for l in lines] == [2, 1, 2]
        assert lines[1]["package_id"] == middle["package_id"]
        attempts = checked(hub.get(path + "/attempts"))["items"]
        assert [a["line_id"] for a in attempts[3:]] == ids
        for retry, old in zip((lines[0], lines[2]), retries, strict=True):
            group = checked(hub.get("packages/" + retry["package_id"]))
            assert group["previous_package_id"] == old["package_id"]
            assert (
                checked(hub.get("packages/" + old["package_id"]))["status"]
                == "rejected"
            )

        # No third attempt without an explicit new inspection and start.
        q = review(hub, path, q, token, (1,))
        assert not q["held"] and q["state"] == "paused"
        assert q["accepted"] == 2 and not q["pending"]
        assert checked(hub.get(path + "/attempts"))["items"] == attempts
        token = begin(hub, path, q)
        q = wait_review(hub, path, token)
        assert q["pending"] == 1
        q = review(hub, path, q, token)
        assert [l["attempts"] for l in q["visits"][0]["lines"]] == [2, 1, 3]
        assert not q["held"] and q["next_visit_id"] == q["visits"][1]["visit_id"]
        assert all(not l["attempts"] for l in q["visits"][1]["lines"])


def test_each_retake_waits_for_approval_before_next_configuration(hub):
    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=1, n=2)
        path = save(hub, base, {**scope, "review": "each"})
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        q = review(hub, path, q, token, (0,))
        assert not q["held"] and q["state"] == "paused"
        token = begin(hub, path, q)
        q = wait_review(hub, path, token)
        assert q["pending"] == 1
        assert [l["attempts"] for l in q["visits"][0]["lines"]] == [2, 0]
        q = review(hub, path, q, token)
        q = wait_review(hub, path, token)
        assert q["pending"] == 1 and q["accepted"] == 1
        assert [l["attempts"] for l in q["visits"][0]["lines"]] == [2, 1]
        assert review(hub, path, q, token)["state"] == "completed"
