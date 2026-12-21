from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from threading import Barrier

import pytest
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_plans import checked, create_plans

from csi_lab.app import create_app
from csi_lab.archive import Binding, End, finish, receive, seal
from csi_lab.frames import Frame, pack
from csi_lab.http import Problem
from csi_lab.recording import progress, release
from csi_lab.store import digest, one, uid

hub = hub_fixture


class Bench:
    """Fake already-prepared devices, with the real database, command API and archive."""

    def __init__(self, hub):
        self.hub = hub
        _, items = create_plans(hub)
        task = items[0]
        self.plan = task["plan_version_id"]
        self.task = task["task_id"]
        self.store = hub.app.state.store
        self.station = checked(hub.get(f"plans/{self.plan}/stations"))["items"][0][
            "station_id"
        ]
        self.path = f"stations/{self.station}/"
        self.session = uid()
        self.epoch = 10
        with self.store.transaction(True) as cx:
            config = one(cx, "SELECT radio FROM task WHERE task_id=?", self.task)[
                "radio"
            ]
            cx.execute(
                """INSERT INTO session(session_id,task_id,client_id,state,hub_epoch,generation,frame_epoch,config,config_hash,created_at)
             VALUES(?,?,(SELECT client_id FROM client LIMIT 1),'ready',?,1,1,?,?,1)""",
                (self.session, self.task, self.store.epoch, config, digest(config)),
            )
            for role, device_id in cx.execute(
                "SELECT role,device_id FROM task_rx WHERE task_id=?", (self.task,)
            ):
                cx.execute(
                    "INSERT INTO node(node_id,name,token_hash,node_instance_id,created_at) VALUES(?,?,?,?,1)",
                    (role, role, digest(role), role),
                )
                cx.execute(
                    "INSERT INTO session_device VALUES(?,?,?,?,?,'usb','{}')",
                    (self.session, device_id, role, role, role),
                )
        self.req = {
            "plan_version_id": self.plan,
            "session_id": self.session,
            "generation": 1,
            "reason": "test",
            "arrival": {
                "confirmed": True,
                "tx": {"source": "planned"},
                "rx": [
                    {"role": "A", "source": "planned"},
                    {"role": "B", "source": "measured", "xyz_m": [2.1, 3, 1]},
                ],
            },
            "capture": {"target_count": 100, "settle_ms": 3000},
        }

    def start(self):
        version = checked(self.hub.get("stations/" + self.station))["version"]
        options = {"headers": headers(uid(), version), "json": self.req}
        run = checked(self.hub.post(self.path + "runs", **options))
        assert checked(self.hub.post(self.path + "runs", **options)) == run
        assert run["state"] == "settling" and not run["package_id"]
        self.key = run["run_id"]
        self.epoch += 1
        with self.store.transaction(True) as cx:
            progress(cx, self.key, {"settling"}, "arming", frame_epoch=self.epoch)

    def trigger(self):
        with self.store.transaction(True) as cx:
            self.run = release(cx, self.key, 1)
        self.pid = self.run["package_id"]
        self.items = {r["role"]: r["item_id"] for r in self.run["items"]}
        self.req["previous_package_id"] = self.pid
        assert len(self.items) == 2

    def ctx(self, r):
        return Binding(r, r, self.store.epoch, self.session, 1, self.epoch, self.pid)

    def push(self, r, start=0, count=100, no=0, offset=0):
        content = pack(
            [
                Frame(
                    i,
                    i + offset,
                    10000 * (i + offset),
                    0,
                    None,
                    4,
                    1,
                    0,
                    0,
                    -44,
                    None,
                    bytes([i % 128, 1]) * 245,
                )
                for i in range(start, start + count)
            ]
        )
        return receive(
            self.store,
            self.ctx(r),
            self.items[r],
            no,
            content,
            sha256(content).hexdigest(),
        )

    def end(self, r, n=100, chunks=1, offset=0):
        seq = n - 1 + offset
        return finish(
            self.store,
            self.ctx(r),
            self.items[r],
            End(
                chunk_count=chunks,
                record_count=n,
                last_seq=seq,
                last_tx_us=10000 * seq,
                crc_errors=0,
                drops=0,
                end_reason="complete",
            ),
        )

    def drain(self):
        with self.store.transaction(True) as cx:
            progress(cx, self.key, {"recording"}, "draining")
        return seal(self.store, self.key)

    def review(self, decision, prior=None):
        pkg = checked(self.hub.get(f"packages/{self.pid}"))
        return self.hub.post(
            f"packages/{self.pid}/reviews",
            json={
                "decision": decision,
                "prior_review_id": prior,
                "evidence": {k: "checked" for k in self.items.values()},
                "reason": "B 受扰" if decision == "rejected" else "复查",
            },
            headers=headers(uid(), pkg["version"]),
        )

    def stats(self):
        return checked(self.hub.get("coverage", params={"task_id": self.task}))


def test_ordinary_session_needs_an_explicit_idle_handoff(hub):
    from csi_lab.store import now

    b = Bench(hub)
    phone = client(hub.app)
    invite = checked(
        hub.post("access/invitations", json={"name": "换端", "kind": "client"})
    )
    auth(phone, invite["code"], "pair")
    root = f"sessions/{b.session}"
    data = {"generation": 1}

    def send(c, path, version=1):
        return c.post(root + "/" + path, json=data, headers=headers(uid(), version))

    assert send(phone, "lease").status_code == 409
    assert send(phone, "stop").status_code == 409
    assert phone.post(b.path + "preflight", json=b.req).status_code == 409
    with b.store.transaction(True) as cx:
        cx.execute("UPDATE node SET last_seen_at=?", (now(),))
    checked(send(hub, "lease"))
    session = checked(send(phone, "claim"))
    assert session["state"] == "ready" and session["version"] == 2
    assert (
        session["client_id"] == checked(phone.get("snapshot"))["identity"]["client_id"]
    )
    assert not checked(hub.get("snapshot"))["active_run"]
    assert send(hub, "lease").status_code == 409
    assert send(hub, "stop", 2).status_code == 409
    assert send(hub, "claim", 1).status_code == 412
    checked(send(phone, "lease", 2))
    with b.store.transaction(True) as cx:
        cx.execute("UPDATE session SET lease_until=?", (now() - 1,))
    assert send(hub, "claim", 2).status_code == 409


def test_two_clients_one_capture(hub):
    b = Bench(hub)
    phone = client(hub.app)
    invite = checked(
        hub.post("access/invitations", json={"name": "现场手机", "kind": "client"})
    )
    auth(phone, invite["code"], "pair")
    clients = [hub, phone]
    version = checked(hub.get("stations/" + b.station))["version"]
    gate = Barrier(2)

    def start_here(c):
        gate.wait(timeout=10)
        return c.post(b.path + "runs", json=b.req, headers=headers(uid(), version))

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(start_here, clients))
    assert sorted(r.status_code for r in results) == [202, 409]
    winner = next(n for n, r in enumerate(results) if r.status_code == 202)
    assert winner == 0
    b.key = results[winner].json()["run_id"]
    assert (
        phone.post(
            f"sessions/{b.session}/claim",
            json={"generation": 1},
            headers=headers(uid()),
        ).status_code
        == 409
    )
    assert (
        phone.post(
            f"runs/{b.key}/cancel",
            json={"package_id": None, "reason": "只读终端"},
            headers=headers(uid()),
        ).status_code
        == 409
    )
    with b.store.transaction(True) as cx:
        b.epoch += 1
        progress(cx, b.key, {"settling"}, "arming", frame_epoch=b.epoch)
    b.trigger()
    for r in "AB":
        b.push(r)
        b.end(r)
    b.drain()
    for c in clients:
        assert checked(c.get("runs/" + b.key))["package_id"] == b.pid
        assert [p["package_id"] for p in checked(c.get("packages"))["items"]] == [b.pid]
    b.hub = clients[1 - winner]
    checked(b.review("accepted"))
    with b.store.transaction() as cx:
        assert (
            one(cx, "SELECT client_id FROM run WHERE run_id=?", b.key)["client_id"]
            != one(cx, "SELECT client_id FROM review WHERE package_id=?", b.pid)[
                "client_id"
            ]
        )


def test_reject_retry_correct(hub):
    b = Bench(hub)
    first = None
    for j in range(3):
        b.start()
        b.trigger()
        if not first:
            first = b.pid
            original = b.items["A"]
        assert b.push("A", count=60) == b.push("A", count=60)
        with pytest.raises(Problem, match="未按序"):
            b.push("A", 60, 40, 2)
        b.push("A", 60, 40, 1)
        assert b.end("A", 100, 2) == b.end("A", 100, 2)
        b.push("B")
        b.end("B")
        result = b.drain()
        assert result["matched"] == 100 and result["status"] == "pending_review"
        assert b.push("B")["sealed"]
        assert hub.post(b.path + "preflight", json=b.req).status_code == 409
        reply = checked(b.review("rejected" if j == 0 else "accepted"))
        assert b.stats()["completed"] == int(j > 0)
    assert b.review("rejected").status_code == 409
    checked(b.review("rejected", reply["review_id"]))
    assert b.stats()["completed"] == 1
    assert len(checked(hub.get(b.path + "history"))["items"]) == 3
    pkg = checked(hub.get(f"packages/{first}"))
    assert pkg["status"] == "rejected"
    assert pkg["items"][1]["placement"]["xyz_m"] == [2.1, 3, 1]
    assert (
        len(checked(hub.get(f"items/{original}/frames?scope=selected"))["items"]) == 100
    )
    assert len(checked(hub.get(f"packages/{first}/events"))["items"]) == 100
    location = pkg["items"][1]["location_id"]
    assert len(checked(hub.get(f"locations/{location}/items"))["items"]) == 3


@pytest.mark.parametrize(
    "case", ["lost_end", "mismatch", "cancel", "conflict", "corruption"]
)
def test_partial(hub, case):
    b = Bench(hub)
    b.start()
    b.trigger()
    b.push("A")
    b.push("B", offset=int(case == "mismatch"))
    b.end("A")
    if case != "lost_end":
        b.end("B", offset=int(case == "mismatch"))
    if case == "cancel":
        checked(
            hub.post(
                f"runs/{b.key}/cancel",
                headers=headers(uid(), b.run["version"]),
                json={"package_id": b.pid, "reason": "stop"},
            )
        )
    if case == "conflict":
        with pytest.raises(Problem, match="不同"):
            b.push("A", offset=4)
    if case == "corruption":
        with b.store.transaction() as cx:
            path = one(
                cx, "SELECT relative_path FROM asset JOIN chunk USING(asset_id) LIMIT 1"
            )["relative_path"]
        (b.store.root / path).write_bytes(b"bad")
    pkg = seal(b.store, b.key) if case in ("cancel", "conflict") else b.drain()
    assert pkg["status"] == "incomplete"
    if case == "mismatch":
        assert pkg["matched"] == 99
    assert b.review("accepted").status_code == 409
    assert b.stats()["retry"] == 1


def test_cancel_and_late_release(hub):
    b = Bench(hub)
    b.start()
    data = {"package_id": None, "reason": "cancel"}
    checked(hub.post(f"runs/{b.key}/cancel", headers=headers(uid(), 2), json=data))
    with pytest.raises(Problem):
        b.trigger()
    assert not checked(hub.get("packages"))["items"]
    b.start()
    b.trigger()
    assert (
        hub.post(
            f"runs/{b.key}/cancel", headers=headers(uid(), 2), json=data
        ).status_code
        == 412
    )
    with pytest.raises(Problem):
        b.end("A")
    with pytest.raises(Problem):
        finish(
            b.store,
            replace(b.ctx("A"), frame_epoch=1),
            b.items["A"],
            End(
                chunk_count=0,
                record_count=0,
                last_seq=None,
                last_tx_us=None,
                crc_errors=0,
                drops=0,
                end_reason="empty",
            ),
        )


@pytest.mark.parametrize("complete", [False, True])
def test_reboot(tmp_path, complete):
    with client(create_app(tmp_path, "first")) as c:
        auth(c)
        b = Bench(c)
        b.start()
        b.trigger()
        b.push("A")
        b.end("A")
        if complete:
            b.push("B")
            b.end("B")
            b.drain()
    with client(create_app(tmp_path, "next")) as c:
        auth(c, "next")
        b.hub = c
        snap = checked(c.get("snapshot"))
        assert bool(snap["pending_review"]) == complete
        assert not snap["active_run"] and not snap["session"]
        assert checked(c.get(f"items/{b.items['A']}/frames"))["total"] == 100
        if complete:
            checked(b.review("accepted"))
        else:
            assert checked(c.get(f"runs/{b.key}"))["state"] == "interrupted"
