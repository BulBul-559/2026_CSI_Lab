"""End-to-end direction tests with simulated radios and a real Hub."""

import pytest
from test_hub import hub as hub_fixture
from test_joint import checked, post, ready, save, six, wait_review

from csi_lab.store import uid
from web.tests.simulator import simulate

hub = hub_fixture


@pytest.mark.parametrize(
    "direction,expected", [("UL", ["UL:A", "UL:B"]), ("BOTH", ["DL", "UL:B"])]
)
def test_station_groups(hub, direction, expected):
    capture_groups(hub, direction, expected)


def capture_groups(hub, direction, expected):
    with simulate(hub.app.state.store, wired=direction == "BOTH"):
        ready(hub)
        base, scope = six(hub, points=1, n=1, direction=direction)
        path = save(hub, base, scope)
        q = checked(hub.get(path))
        visit = q["visits"][0]
        assert [line["leg"] for line in visit["lines"]] == expected
        task = q["plans"][scope["task_ids"][0]]
        bs = task["tx_device_id"]
        ues = {p["role"]: p["device_id"] for p in task["radio"]["rx"]}
        check = checked(hub.get(path + "/inspect"))
        assert check["can_start"], check
        token = uid()
        checked(
            post(
                hub,
                path + "/start",
                {
                    "token": token,
                    "fingerprint": check["fingerprint"],
                    "visit_id": visit["visit_id"],
                    "arrival": {
                        "confirmed": True,
                        "tx": {"source": "planned"},
                        "rx": [{"role": r, "source": "planned"} for r in ues],
                    },
                },
                q["version"],
            )
        )
        for i, leg in enumerate(expected):
            q = wait_review(hub, path, token)
            line = q["visits"][0]["lines"][i]
            pkg = checked(hub.get("packages/" + line["package_id"]))
            assert pkg["leg"] == leg and pkg["matched"] == 100
            (item,) = pkg["items"]
            role = item["role"]
            assert item["device_id"] == (bs if leg.startswith("UL") else ues[role])
            run = checked(hub.get("runs/" + line["run_id"]))
            assert run["arrival"]["physical_tx"]["device_id"] == (
                ues[role] if leg.startswith("UL") else bs
            )
            checked(
                post(
                    hub,
                    path + "/reviews",
                    {
                        "token": token,
                        "visit_id": visit["visit_id"],
                        "selected": [
                            {
                                "package_id": pkg["package_id"],
                                "version": pkg["version"],
                                "decision": "accepted",
                                "evidence": {item["item_id"]: "模拟验收"},
                            }
                        ],
                    },
                    q["version"],
                )
            )
            progress = checked(hub.get("coverage?task_id=" + task["task_id"]))
            assert progress["completed"] == i
            assert (
                checked(hub.get("plans/" + task["active_plan_version_id"] + "/map"))[
                    "coverage"
                ]["completed"]
                == i
            )
        assert checked(hub.get(path))["state"] == "completed"
        assert checked(hub.post(base + "/preview", json=scope))["groups"] == 0
        return task


def test_uplink_batch_retry_only_missing_leg(hub):
    from test_joint import begin

    with simulate(hub.app.state.store):
        ready(hub)
        base, scope = six(hub, points=1, n=1, direction="UL")
        path = save(hub, base, {**scope, "review": "visit"})
        token = begin(hub, path, checked(hub.get(path)))
        q = wait_review(hub, path, token)
        visit = q["visits"][0]
        selected = []
        for line in visit["lines"]:
            p = checked(hub.get("packages/" + line["package_id"]))
            assert p["status"] == "pending_review"
            selected.append(
                {
                    "package_id": p["package_id"],
                    "decision": "accepted" if p["leg"] == "UL:A" else "rejected",
                    "reason": "模拟复核",
                    "version": p["version"],
                    "evidence": {p["items"][0]["item_id"]: "检查"},
                }
            )
        checked(
            post(
                hub,
                path + "/reviews",
                {"visit_id": visit["visit_id"], "selected": selected, "token": token},
                q["version"],
            )
        )
        gaps = checked(hub.post(base + "/preview", json=scope))
        assert [l["leg"] for l in gaps["visits"][0]["lines"]] == ["UL:B"]
        result = checked(
            hub.post("catalog/search", json={"filters": {"direction": "UL"}})
        )
        assert result["total"] == 2
        assert all(
            r["device_id"] == r["bs_device_id"]
            and r["tx_device_id"] == r["ue_device_id"]
            for r in result["items"]
        )
        assert (
            checked(hub.post("catalog/search", json={"filters": {"direction": "DL"}}))[
                "total"
            ]
            == 0
        )
