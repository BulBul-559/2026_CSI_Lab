"""Queue ownership and command replay across independent clients and Hub lifespans."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event

from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_joint import post, ready, save, selection, six, wait_review
from test_plans import checked

from csi_lab.app import create_app
from csi_lab.store import uid
from web.tests.simulator import Boards, simulate

hub = hub_fixture


def start_request(c, path):
    queue = checked(c.get(path))
    check = checked(c.get(path + "/inspect"))
    assert check["can_start"], check
    return {
        "headers": headers(uid(), queue["version"]),
        "json": {
            "token": uid(),
            "fingerprint": check["fingerprint"],
            "visit_id": check["visit_id"],
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [
                    {"role": "A", "source": "planned"},
                    {"role": "B", "source": "measured", "xyz_m": [2.1, 0, 1]},
                ],
            },
        },
    }


def test_two_clients_race_for_one_queue(hub, monkeypatch):
    configuring, release = Event(), Event()
    configure = Boards.configure

    def hold(self, *args, **kwargs):
        configuring.set()
        assert release.wait(8)
        return configure(self, *args, **kwargs)

    monkeypatch.setattr(Boards, "configure", hold)
    with closing(client(hub.app)) as phone, simulate(hub.app.state.store):
        invite = checked(
            hub.post("access/invitations", json={"name": "手机", "kind": "client"})
        )
        desktop = checked(hub.get("access/me"))
        mobile = auth(phone, invite["code"], "pair")
        assert desktop["client_id"] != mobile["client_id"]
        assert desktop["operator_id"] == mobile["operator_id"]
        ready(hub)
        base, scope = six(hub, points=1, n=2)
        path = save(hub, base, scope)
        clients = (hub, phone)
        requests = [start_request(c, path) for c in clients]
        gate = Barrier(2)

        def start(index):
            gate.wait(timeout=10)
            return clients[index].post(path + "/start", **requests[index])

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start, range(2)))
        statuses = [r.status_code for r in results]
        assert sorted(statuses) == [202, 412], [r.text for r in results]
        winner = statuses.index(202)
        owner, other = clients[winner], clients[1 - winner]
        try:
            assert configuring.wait(5)
            session = checked(other.get("snapshot"))["session"]
            assert session["queue_id"] == path.split("/")[-1]
            assert session["device_check_id"] is None
        finally:
            release.set()
        token = requests[winner]["json"]["token"]
        # The lease stays with the winning browser even if the other knows its token.
        denied = post(other, path + "/lease", {"token": token})
        assert (
            denied.status_code == 409 and denied.json()["error"]["code"] == "LEASE_LOST"
        )
        checked(post(owner, path + "/lease", {"token": token}))
        queue = wait_review(owner, path, token)
        assert queue["held"] and queue["pending"] == 1
        first, second = queue["visits"][0]["lines"]
        assert [first["attempts"], second["attempts"]] == [1, 0]
        (run,) = checked(other.get("runs"))["items"]
        assert run["client_id"] == (desktop, mobile)[winner]["client_id"]
        assert run["run_id"] == first["run_id"] and run["state"] == "completed"


def test_restart_replays_start_without_recapturing_visit(tmp_path):
    with client(create_app(tmp_path, "first")) as c, simulate(c.app.state.store):
        who = auth(c)
        ready(c)
        base, scope = six(c, points=2, n=2)
        path = save(c, base, {**scope, "review": "visit"})
        original = start_request(c, path)
        started = checked(c.post(path + "/start", **original))
        token = original["json"]["token"]
        queue = wait_review(c, path, token)
        assert queue["held"] and queue["pending"] == 2
        attempts = checked(c.get(path + "/attempts"))["items"]
        assert len(attempts) == 2 and all(a["package_id"] for a in attempts)
        epoch = checked(c.get("snapshot"))["hub_epoch"]
        cookie = c.cookies["lab_session"]

    with client(create_app(tmp_path, "restart")) as c:
        # Reuse the paired browser session and refresh only the per-process CSRF token.
        c.cookies.set("lab_session", cookie)
        current = checked(c.get("access/me"))
        assert current["client_id"] == who["client_id"]
        c.headers.update(
            {
                "X-Operator-ID": current["operator_id"],
                "X-CSRF-Token": current["csrf_token"],
            }
        )
        snapshot = checked(c.get("snapshot"))
        assert snapshot["hub_epoch"] != epoch and not snapshot["active_run"]
        assert all(
            p["queue_id"] == path.split("/")[-1] for p in snapshot["pending_review"]
        )
        assert {p["package_id"] for p in snapshot["pending_review"]} == {
            a["package_id"] for a in attempts
        }
        recovered = checked(c.get(path))
        assert recovered["state"] == "paused" and not recovered["held"]
        assert recovered["pending"] == 2 and recovered["visits"] == queue["visits"]

        replay = c.post(path + "/start", **original)
        assert (
            replay.status_code == 202
            and replay.headers["Idempotency-Replayed"] == "true"
        )
        assert replay.json() == started
        denied = post(c, path + "/lease", {"token": token})
        assert (
            denied.status_code == 409 and denied.json()["error"]["code"] == "LEASE_LOST"
        )
        assert checked(c.get(path)) == recovered
        blocked = c.get(path + "/inspect")
        assert (
            blocked.status_code == 409
            and blocked.json()["error"]["code"] == "REVIEW_REQUIRED"
        )

        body = selection(c, recovered["visits"][0], None)
        checked(post(c, path + "/reviews", body, recovered["version"]))
        after = checked(c.get(path))
        assert after["accepted"] == 2 and after["pending"] == 0
        assert after["state"] == "paused" and not after["held"]
        assert after["next_visit_id"] == after["visits"][1]["visit_id"]
        assert all(line["attempts"] == 0 for line in after["visits"][1]["lines"])
        assert checked(c.get(path + "/attempts"))["items"] == attempts
        assert {r["run_id"] for r in checked(c.get("runs"))["items"]} == {
            a["run_id"] for a in attempts
        }
