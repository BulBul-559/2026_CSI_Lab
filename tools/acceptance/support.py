"""Reusable HTTP client and small rehearsal plan for isolated stores."""

from fastapi.testclient import TestClient

from csi_lab.store import uid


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


def headers(key="K", version=1):
    return {"Idempotency-Key": key, "If-Match": f'"{version}"'}


def create(c, key="K", name="室内"):
    return c.post(
        "projects",
        json={"name": name, "place": "115", "owner": "个人"},
        headers=headers(key),
    )


FRAME = {
    "origin": "西南角",
    "axis_directions": ["north", "east", "up"],
    "handedness": "left",
    "ground_z_m": 0,
    "reference": "底座",
}


def scene(c, model=None, registration=None):
    project = create(c).json()["id"]
    return c.post(
        f"projects/{project}/scenes",
        headers=headers("S"),
        json={
            "description": "教四",
            "frame": FRAME,
            "model_asset_id": model,
            "registration": registration,
        },
    )


def checked(resp):
    assert resp.is_success, resp.text
    return resp.json()


def publish(hub, plan):
    return hub.post(
        "tasks/" + plan["task_id"] + "/publish-plan",
        json={
            name: plan[name]
            for name in ("plan_version_id", "base_plan_version_id", "preview_hash")
        },
        headers=headers("publish" + plan["task_id"], plan["version"]),
    )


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
