"""Joint route tests using the real coordinator, isolated HTTP clients and virtual boards."""

import time

from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked, publish
from test_scene import scene

from csi_lab.store import uid
from web.tests.simulator import simulate

hub = hub_fixture


def post(c, path, data, version=1):
    return c.post(path, headers=headers(uid(), version), json=data)


def six(c, points=17, n=6, settle_ms=0, direction="DL"):
    root = "scenes/" + checked(scene(c))["scene_version_id"] + "/"
    tx = checked(
        post(
            c,
            root + "tx-sites",
            {"items": [{"code": "T001", "reference": "base", "xyz_m": [1, 1, 1]}]},
        )
    )["items"][0]
    loc = checked(
        post(
            c,
            root + "locations",
            {
                "items": [
                    {
                        "code": f"R{i:03}",
                        "reference": "base",
                        "xyz_m": [i % 6, i // 6, 1],
                    }
                    for i in range(1, points + 2)
                ]
            },
        )
    )["items"]
    a, b, s = [d["device_id"] for d in checked(c.get("devices"))["items"]]
    if direction == "UL":
        b, s = s, b
    job = checked(
        post(
            c,
            root + "jobs",
            {
                "name": "六种配置",
                "direction": direction,
                "tx_site_ids": [tx["tx_site_id"]],
                "radio_options": [
                    {"channel": ch, "mode_id": mode, "period_us": 10000}
                    for ch in (1, 6, 11)
                    for mode in (4, 1)
                ][:n],
                "device_sets": [
                    {
                        "tx_device_id": a if direction == "BOTH" else s,
                        "rx": [
                            {
                                "role": "A",
                                "device_id": a,
                                "movement": "fixed",
                                "purpose": "reference",
                            },
                            {"role": "B", "device_id": b},
                        ][1 if direction == "BOTH" else 0 :],
                    }
                ],
            },
        )
    )
    path = "jobs/" + job["job_id"] + "/"
    data = {
        "combinations": [f"0.{i}.0" for i in range(n)],
        "stations": [
            {
                "rx": [
                    {"role": "A", "location_id": loc[0]["location_id"]},
                    {"role": "B", "location_id": x["location_id"]},
                ]
            }
            for x in loc[1:]
        ],
        "capture": {"target_count": 100, "settle_ms": settle_ms},
    }
    if direction == "BOTH":
        for station in data["stations"]:
            station["rx"] = station["rx"][1:]
    data["preview_hash"] = checked(c.post(path + "task-preview", json=data))[
        "preview_hash"
    ]
    tasks = checked(post(c, path + "tasks", data))["items"]
    for task in tasks:
        checked(publish(c, task))
    return path + "queues", {
        "task_ids": [task["task_id"] for task in tasks],
        "setup_note": "确认本次各配置的安装及朝向相同",
    }


def save(c, base, scope):
    snap = checked(c.post(base + "/preview", json=scope))
    out = checked(post(c, base, {"scope": scope, "preview_hash": snap["preview_hash"]}))
    return "queues/" + out["queue_id"]


def test_joint_orders(hub):
    root, scope = six(hub)
    alone = checked(hub.post(root + "/preview", json={"task_ids": scope["task_ids"]}))
    assert len(alone["visits"]) == 102
    ids = set()
    for order in ["rx", "tx", "shortest", "custom", "task"]:
        plan = checked(hub.post(root + "/preview", json={**scope, "order": order}))
        assert len(plan["visits"]) == (102 if order == "task" else 17)
        assert plan["scope"]["review"] == "each"
        current = {l["station_id"] for v in plan["visits"] for l in v["lines"]}
        assert len(current) == 102 and (not ids or current == ids)
        ids = current
    path = save(hub, root, scope)
    q = checked(hub.get(path))
    order = [
        [l["line_id"] for l in reversed(v["lines"])] for v in reversed(q["visits"])
    ]
    assert post(hub, path + "/reorder", {"visits": order[:-1]}).status_code == 409
    checked(post(hub, path + "/reorder", {"visits": order}))
    assert checked(hub.get(path))["visits"][0]["lines"][0]["line_id"] == order[0][0]


def begin(c, path, q, xyz=None):
    check = checked(c.get(path + "/inspect"))
    assert check["can_start"], check
    args = {
        "token": uid(),
        "fingerprint": check["fingerprint"],
        "visit_id": check["visit_id"],
        "arrival": {
            "confirmed": True,
            "tx": {"source": "planned"},
            "rx": [
                {"role": "A", "source": "planned"},
                {"role": "B", "source": "measured", "xyz_m": xyz or [2.1, 0, 1]},
            ],
        },
    }
    checked(post(c, path + "/start", args, q["version"]))
    assert post(
        c, path + "/start", {**args, "token": uid()}, q["version"]
    ).status_code in (409, 412)
    return args["token"]


def wait_review(c, path, token):
    start = last = time.monotonic()
    while True:
        q = checked(c.get(path))
        if q["state"] != "running":
            assert q["state"] == "review", (
                q["state"],
                q["fault"],
                q["visits"][0]["lines"],
            )
            return q
        if time.monotonic() - last > 4:
            checked(post(c, path + "/lease", {"token": token}))
            last = time.monotonic()
        assert time.monotonic() - start < 90
        time.sleep(0.15)


def selection(c, v, token, xyz=None):
    selected = []
    for l in v["lines"]:
        if l["state"] != "review":
            continue
        pkg = checked(c.get("packages/" + l["package_id"]))
        assert len(pkg["items"]) == 2
        assert pkg["station_id"] == l["station_id"]
        assert pkg["items"][1]["placement"]["xyz_m"] == (xyz or [2.1, 0, 1])
        selected.append(
            {
                "package_id": l["package_id"],
                "version": pkg["version"],
                "decision": "accepted",
                "evidence": {i["item_id"]: "模拟验证" for i in pkg["items"]},
            }
        )
    return {"selected": selected, "visit_id": v["visit_id"], "token": token}


def ready(c):
    stop = time.monotonic() + 12
    while not all(d.get("physical_id") for d in checked(c.get("inventory"))["devices"]):
        assert time.monotonic() < stop
        time.sleep(0.15)


def test_joint_review(hub):
    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=1, n=2)
        path = save(hub, base, {**scope, "review": "visit"})
        token = begin(hub, path, checked(hub.get(path)))
        assert post(hub, path + "/lease", {"token": uid()}).status_code == 409
        q = wait_review(hub, path, token)
        visit = q["visits"][0]
        assert q["pending"] == 2
        body = selection(hub, visit, token)
        assert (
            post(
                hub, path + "/reviews", {**body, "token": uid()}, q["version"]
            ).status_code
            == 409
        )
        body["selected"][1]["version"] += 1
        assert post(hub, path + "/reviews", body, q["version"]).status_code == 409
        assert checked(hub.get(path))["pending"] == 2
        body["selected"][1]["version"] -= 1
        body["selected"][1].update(decision="rejected", reason="质量异常")
        checked(post(hub, path + "/reviews", body, q["version"]))
        assert checked(hub.post(base + "/preview", json=scope))["groups"] == 1
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        visit = q["visits"][0]
        assert [l["attempts"] for l in visit["lines"]] == [1, 2]
        checked(
            post(hub, path + "/reviews", selection(hub, visit, token), q["version"])
        )
        assert checked(hub.get(path))["state"] == "completed"
        assert len(checked(hub.get(path + "/attempts"))["items"]) == 3
        assert checked(hub.post(base + "/preview", json=scope))["groups"] == 0


def test_default_review_and_failure_four(hub, monkeypatch):
    from web.tests.simulator import Boards

    original = Boards.configure
    failed = []

    def configure(self, p, observation):
        cfg = p["config"]
        if cfg["channel"] == 6 and cfg["mode_id"] == 1 and not failed:
            failed.append(True)
            raise ValueError("第四组模拟掉线")
        return original(self, p, observation)

    monkeypatch.setattr(Boards, "configure", configure)
    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=1)
        path = save(hub, base, scope)
        token = begin(hub, path, checked(hub.get(path)))
        for i in range(3):
            q = wait_review(hub, path, token)
            assert q["pending"] == 1 and q["accepted"] == i
            v = q["visits"][0]
            assert v["lines"][i]["state"] == "review"
            assert all(l["attempts"] == 0 for l in v["lines"][i + 1 :])
            checked(
                post(hub, path + "/reviews", selection(hub, v, token), q["version"])
            )
        deadline = time.monotonic() + 10
        while (q := checked(hub.get(path)))["state"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.12)
        assert q["state"] == "faulted" and q["accepted"] == 3
        assert [l["attempts"] for l in q["visits"][0]["lines"]] == [1, 1, 1, 1, 0, 0]
        token = begin(hub, path, q)
        for i in range(3):
            q = wait_review(hub, path, token)
            assert q["accepted"] == 3 + i
            checked(
                post(
                    hub,
                    path + "/reviews",
                    selection(hub, q["visits"][0], token),
                    q["version"],
                )
            )
        q = checked(hub.get(path))
        assert q["state"] == "completed"
        assert [l["attempts"] for l in q["visits"][0]["lines"]] == [1, 1, 1, 2, 1, 1]
        assert len({l["session_id"] for l in q["visits"][0]["lines"]}) == 6


def test_external_pending_and_restart(hub):
    from csi_lab import joint

    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=2, n=2)
        path = save(hub, base, scope)
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        with hub.app.state.store.transaction(True) as cx:
            joint.recover(cx)
        assert post(hub, path + "/lease", {"token": token}).status_code == 409
        assert checked(hub.get(path))["state"] == "paused"
        other = save(hub, base, {**scope, "review": "visit"})
        assert hub.get(other + "/inspect").status_code == 409
        assert hub.get(path + "/inspect").status_code == 409
        assert checked(hub.get(path))["pending"] == 1
        assert q["visits"][1]["lines"][0]["attempts"] == 0


def test_joint_cancel_requires_current_holder(hub):
    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=1, n=2, settle_ms=15000)
        path = save(hub, base, scope)
        token = begin(hub, path, checked(hub.get(path)))
        deadline = time.monotonic() + 15
        while not (s := checked(hub.get(path + "/status"))).get("run"):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        run = s["run"]
        assert run["state"] == "settling" and set(s["paths"]) == {"tx", "A", "B"}
        url = "runs/" + run["run_id"] + "/cancel"
        body = {"package_id": None, "reason": "现场位置变化"}
        for other in [body, {**body, "token": uid()}]:
            assert post(hub, url, other, run["version"]).status_code == 409
        checked(post(hub, url, {**body, "token": token}, run["version"]))
        deadline = time.monotonic() + 12
        while (q := checked(hub.get(path)))["held"]:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert q["state"] == "faulted"
        a, b = q["visits"][0]["lines"]
        assert a["run_state"] == "cancelled" and not a["package_id"]
        assert a["failure"] == "现场位置变化" and b["attempts"] == 0
