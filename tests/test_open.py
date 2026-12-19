from fastapi.testclient import TestClient
from test_hub import auth, client, create, headers
from test_plans import checked

from csi_lab.app import create_app
from csi_lab.nodes import node_app


def test_trial_clients(tmp_path):
    with client(create_app(tmp_path)) as c:
        assert checked(c.get("health"))["open_access"]
        assert not c.cookies
        assert (
            c.get("projects", headers={"origin": "https://other.invalid"}).status_code
            == 403
        )
        assert not c.cookies
        assert create(c).status_code == 201
        first = checked(c.get("access/me"))
        assert first["open_access"] and first["local"] and not first["csrf_token"]
        assert checked(c.get("access/me"))["client_id"] == first["client_id"]
        second = client(c.app)
        assert checked(second.get("access/me"))["client_id"] != first["client_id"]
        assert len(checked(second.get("projects"))["items"]) == 1
        op = checked(
            c.post("operators", headers=headers("P"), json={"display_name": "采集员"})
        )
        checked(
            c.put(
                "access/operator",
                headers=headers("S"),
                json={"operator_id": op["operator_id"]},
            )
        )
        assert checked(c.get("access/me"))["display_name"] == "采集员"
        assert checked(second.get("access/me"))["display_name"] == "个人"
        assert (
            c.post(
                "projects",
                headers={**headers("X"), "X-Operator-ID": first["operator_id"]},
                json={"name": "旧身份", "owner": "个人", "place": "115"},
            ).status_code
            == 409
        )
        assert (
            c.post("access/invitations", json={"kind": "node", "name": "x"}).status_code
            == 409
        )
        trial = c.cookies.get("lab_trial")
    with client(create_app(tmp_path)) as c:
        c.cookies.set("lab_trial", trial, domain="127.0.0.1")
        assert checked(c.get("access/me"))["display_name"] == "采集员"
        c.cookies.clear()
        c.cookies.set("lab_trial", "expired", domain="127.0.0.1")
        assert checked(c.get("access/me"))["display_name"] == "个人"
        assert c.cookies.get("lab_trial") != "expired"
    with client(create_app(tmp_path, "secure")) as c:
        c.cookies.set("lab_session", trial)
        assert c.get("projects").status_code == 401
        c.cookies.clear()
        auth(c, "secure")
        assert not checked(c.get("access/me"))["open_access"]


def test_trial_remote(tmp_path):
    with client(create_app(tmp_path, hosts=("127.0.0.1", "example.test"))) as c:
        remote = TestClient(c.app, base_url="https://example.test/api/v1/")
        who = checked(remote.get("access/me"))
        assert who["open_access"] and not who["local"]
        assert remote.get("access/peers").status_code == 403
        assert create(remote).status_code == 201


def test_trial_node(tmp_path):
    data = {"protocol": 1, "name": "MiniHost"}
    url = "https://localhost/node/v1/"
    with (
        client(create_app(tmp_path)) as c,
        TestClient(node_app(c.app.state.store), base_url=url) as n,
    ):
        reg = checked(n.post("pair", json=data))
        n.headers["Authorization"] = "Bearer " + reg["token"]
        hello = {
            "node_id": reg["node_id"],
            "node_instance_id": "first",
            "protocol": 1,
            "driver": "test",
            "devices": [{"firmware_id": 1, "hardware_id": "abc", "port": "COM3"}],
        }
        checked(n.post("hello", json=hello))
        assert checked(c.get("nodes"))["items"][0]["online"]
    with (
        client(create_app(tmp_path, "secure")) as c,
        TestClient(node_app(c.app.state.store), base_url=url) as n,
    ):
        assert n.post("pair", json=data).status_code == 403
        n.headers["Authorization"] = "Bearer " + reg["token"]
        assert n.post("hello", json=hello).status_code == 401
