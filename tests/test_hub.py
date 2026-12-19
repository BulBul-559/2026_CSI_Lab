import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from csi_lab.app import create_app
from csi_lab.store import Store, rows


def client(app):
    return TestClient(
        app, base_url="http://127.0.0.1/api/v1/", client=("127.0.0.1", 5000)
    )


def auth(c, code="first", route="local"):
    result = c.post("access/" + route, json={"code": code, "name": "PC-A"})
    assert result.status_code == 200, result.text
    who = result.json()
    c.headers.update(
        {"X-Operator-ID": who["operator_id"], "X-CSRF-Token": who["csrf_token"]}
    )
    return who


@pytest.fixture
def hub(tmp_path):
    with client(create_app(tmp_path, "first")) as c:
        auth(c)
        yield c


def headers(key="K", version=1):
    return {"Idempotency-Key": key, "If-Match": f'"{version}"'}


def create(c, key="K", name="室内"):
    return c.post(
        "projects",
        json={"name": name, "place": "115", "owner": "个人"},
        headers=headers(key),
    )


def test_pair_and_revoke(hub):
    other = client(hub.app)
    assert other.get("projects").status_code == 401
    assert (
        other.post("access/local", json={"code": "first", "name": "x"}).status_code
        == 403
    )
    assert (
        hub.get("snapshot", headers={"origin": "https://malicious.invalid"}).status_code
        == 403
    )
    invite = hub.post(
        "access/invitations", json={"name": "手机", "kind": "client"}
    ).json()
    phone = auth(other, invite["code"], "pair")
    assert other.get("access/peers").status_code == 403
    assert (
        other.post(
            "access/pair", json={"code": invite["code"], "name": "x"}
        ).status_code
        == 403
    )
    assert (
        other.post(
            "operators", headers=headers(), json={"display_name": "x"}
        ).status_code
        == 403
    )
    assert create(other).status_code == 201
    url = "access/peers/" + phone["client_id"] + "/revoke"
    assert hub.post(url, headers=headers(), json={"reason": "test"}).status_code == 200
    assert other.get("projects").status_code == 401


def test_concurrency_replay(hub):
    with ThreadPoolExecutor(4) as pool:
        created = list(pool.map(lambda _: create(hub), range(5)))
    assert len({r.json()["project_id"] for r in created}) == 1
    assert sum("Idempotency-Replayed" in r.headers for r in created) == 4
    assert create(hub, name="新项目").status_code == 409
    url = "projects/" + created[0].json()["project_id"]

    def change(i):
        return hub.patch(url, headers=headers(str(i)), json={"name": str(i)})

    with ThreadPoolExecutor(2) as pool:
        assert sorted(r.status_code for r in pool.map(change, [1, 2])) == [200, 412]
    assert hub.get(url).headers["ETag"] == '"2"'
    assert create(hub).json()["version"] == 1
    assert hub.get("commands/K").json()["reply"]["name"] == "室内"
    assert hub.get("snapshot").json()["event_id"] == 2
    assert (
        len(
            hub.get("audit", params={"entity_id": created[0].json()["id"]}).json()[
                "items"
            ]
        )
        == 2
    )


def test_identity(hub):
    person = hub.post(
        "operators", headers=headers("O"), json={"display_name": "乙"}
    ).json()
    switch = hub.put(
        "access/operator",
        headers=headers("S"),
        json={"operator_id": person["operator_id"]},
    )
    assert switch.status_code == 200
    assert create(hub).status_code == 409
    hub.headers["X-Operator-ID"] = person["operator_id"]
    assert create(hub).status_code == 201
    assert hub.get("audit").json()["items"][0]["display_name"] == "乙"
    del hub.headers["X-CSRF-Token"]
    assert create(hub, "another").status_code == 403


def test_persistence_and_exclusion(tmp_path):
    with client(create_app(tmp_path, "first")) as c:
        auth(c)
        assert create(c).status_code == 201
        snap = c.get("snapshot").json()
        with pytest.raises(RuntimeError):
            Store(tmp_path).start()
    with client(create_app(tmp_path, "next")) as c:
        auth(c, "next")
        assert c.get("projects").json()["items"][0]["name"] == "室内"
        assert (
            "snapshot.required"
            in c.get("events", params={"hub_epoch": snap["hub_epoch"]}).text
        )
        with c.app.state.store.transaction() as cx:
            assert not rows(cx, "PRAGMA foreign_key_check")
    with sqlite3.connect(tmp_path / "lab.sqlite") as cx:
        cx.execute("PRAGMA user_version=999")
    with pytest.raises(RuntimeError):
        Store(tmp_path).start()


def test_default_and_audit(hub):
    actor = hub.get("access/me").json()["operator_id"]
    url = "operators/" + actor
    assert hub.patch(url, headers=headers(), json={"active": False}).status_code == 409
    assert (
        hub.patch(url, headers=headers("R"), json={"display_name": "甲"}).status_code
        == 200
    )
    other = hub.post(
        "operators", headers=headers("O"), json={"display_name": "乙"}
    ).json()
    assert (
        hub.patch(
            "operators/" + other["id"], headers=headers("D"), json={"is_default": True}
        ).status_code
        == 200
    )
    assert hub.get("operators").json()["items"][0]["operator_id"] == other["id"]
    assert (
        hub.get("audit", params={"entity_id": actor}).json()["items"][0]["display_name"]
        == "个人"
    )
