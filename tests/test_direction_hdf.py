"""Record actual simulated UE legs, publish them and re-open the H5 offline."""

import io
import json

import h5py
import pytest
from test_direction import capture_groups
from test_hub import headers
from test_hub import hub as hub_fixture
from test_joint import checked, post
from test_publication import wait

from csi_lab import reader
from csi_lab.http import Problem
from csi_lab.store import one, uid

hub = hub_fixture


@pytest.mark.parametrize(
    "direction,expected", [("UL", ["UL:A", "UL:B"]), ("BOTH", ["DL", "UL:B"])]
)
def test_direction_publication(hub, tmp_path, direction, expected):
    task = capture_groups(hub, direction, expected)
    with hub.app.state.store.transaction() as cx:
        scene = one(
            cx,
            "SELECT scene_version_id FROM task JOIN job USING(job_id) WHERE task_id=?",
            task["task_id"],
        )["scene_version_id"]
    ues = {r["role"]: r["device_id"] for r in task["radio"]["rx"]}
    bs = task["tx_device_id"]
    spec = {
        "name": "上下行采集",
        "scene_version_id": scene,
        "plan_version_ids": [task["active_plan_version_id"]],
        "roles": list(ues),
        "target_role": "B",
    }
    calibration = checked(
        hub.post("calibration/inspect", json={"task_ids": [task["task_id"]]})
    )
    # In the UL plan UE B is S31, while the BS and UE A are both C5.
    assert [r["allowed"] for r in calibration["entries"]] == (
        [False, True] if direction == "UL" else [False, False]
    )
    if direction == "UL":
        template = {"processing": {"template": True}}
        assert post(hub, "datasets", {**spec, "recipe": template}).status_code == 422
        only_b = checked(
            post(hub, "datasets", {**spec, "roles": ["B"], "recipe": template})
        )
        (source,) = checked(
            hub.get("datasets/" + only_b["dataset_id"] + "/candidates")
        )["items"]
        assert source["leg"] == "UL:B"
    for layout in ("by_rx_tx", "independent"):
        d = checked(post(hub, "datasets", {**spec, "layout": layout}))
        path = "datasets/" + d["dataset_id"]
        options = checked(hub.get(path + "/candidates"))["items"]
        assert sorted(c["leg"] for c in options) == expected
        one_group = checked(
            hub.post(
                path + "/selection-preview",
                json={"picks": [{"package_id": options[0]["package_id"]}]},
            )
        )
        assert one_group["covered"] == 1 and one_group["missing_stations"] == 1
        latest = {"mode": "latest"}
        pre = checked(hub.post(path + "/selection-preview", json=latest))
        assert pre["covered"] == pre["required"] == pre["selected"] == 2
        assert not pre["missing_cells"]
        picked = checked(
            hub.put(
                path + "/selection",
                json={**latest, "preview_hash": pre["preview_hash"]},
                headers=headers(uid(), 1),
            )
        )
        for c in options:
            preview = checked(
                hub.post(
                    path + "/preview",
                    json={"package_id": c["package_id"], "version": picked["version"]},
                )
            )
            assert list(preview["links"]) == c["roles"]
        token = checked(hub.post(path + "/validate", json={}))["validation_hash"]
        rid = checked(post(hub, path + "/releases", {"validation_hash": token}, 2))[
            "release_id"
        ]
        status = wait(hub, rid)
        assert status["state"] == "ready", status
        content = hub.get("releases/" + rid + "/file").content
        file = tmp_path / (layout + ".h5")
        file.write_bytes(content)
        meta = reader.describe(file, external=True)
        assert sorted(g["direction"] for g in meta["groups"].values()) == (
            ["UL"] if direction == "UL" else ["DL", "UL"]
        )
        seen = {}
        with h5py.File(io.BytesIO(content)) as f:
            for gid, g in meta["groups"].items():
                up = g["direction"] == "UL"
                group = f["groups"][gid]
                axes = json.loads(group["dataset"].attrs["scene_index_order"])
                assert axes == (
                    ["ue", "bs", "subcarrier"]
                    if layout == "by_rx_tx"
                    else ["link", "subcarrier"]
                )
                assert group["topology/bs_positions_m"].shape == (1, 3)
                assert group["topology/ue_positions_m"].shape == (len(ues), 3)
                assert (
                    group["topology/tx_positions_m"]
                    == group["topology/" + ("ue" if up else "bs") + "_positions_m"]
                )
                for i in range(g["shape"][0]):
                    idx = {"sample" if layout == "by_rx_tx" else "link": i}
                    data = reader.read_slice(
                        file,
                        meta,
                        reader.Slice(group_id=gid, signal="processed", indices=idx),
                    )
                    p = data["provenance"]
                    assert p["direction"] == data["direction"] == g["direction"]
                    assert p["acquisition_mode"] == "single"
                    event = group["capture/events"][p["event_offset"]]
                    assert group["topology/roles"].asstr()[event["role"]] == p["role"]
                    assert p["tx_device_id"] == (ues[p["role"]] if up else bs)
                    assert p["rx_device_id"] == (bs if up else ues[p["role"]])
                    assert (
                        data["coordinates"]["tx"]["xyz_m"]
                        == p["arrival"]["physical_tx"]["xyz_m"]
                    )
                    assert (
                        data["coordinates"]["rx"]["xyz_m"]
                        == p["arrival"]["physical_rx"][0]["xyz_m"]
                    )
                    seen[p["leg"]] = p["package_id"]
        assert sorted(seen) == expected and len(set(seen.values())) == 2
        with h5py.File(file, "r+") as f:
            f["groups"][gid]["direction"][()] = "DL" if up else "UL"
        with pytest.raises(Problem, match="direction"):
            reader.describe(file, external=True)


def test_legacy_h5_defaults_to_downlink(hub, tmp_path):
    from test_publication import start

    _, path, _, token = start(hub, template=True)
    rid = checked(
        post(
            hub,
            path + "/releases",
            {
                "validation_hash": token,
                "completeness": "partial",
                "note": "兼容历史记录",
            },
            2,
        )
    )["release_id"]
    assert wait(hub, rid)["state"] == "ready"
    file = tmp_path / "legacy.h5"
    file.write_bytes(hub.get("releases/" + rid + "/file").content)
    with h5py.File(file, "r+") as f:
        gid = next(iter(f["groups"]))
        group = f["groups"][gid]
        del group["direction"]
        for attr in ("direction", "tx_role", "rx_role", "scene_index_order"):
            del group["dataset"].attrs[attr]
        for field in (
            "bs_positions_m",
            "bs_labels",
            "ue_positions_m",
            "ue_labels",
            "ue_location_ids",
            "bs_site_ids",
        ):
            del group["topology"][field]
        radio = json.loads(group["radio"][()])
        del radio["direction"]
        group["radio"][()] = json.dumps(radio)
        source = group["capture/sources"]
        for lane in range(2):
            info = json.loads(source[0, 0, lane])
            for row in (info, info["arrival"]):
                for key in ("direction", "leg", "physical_rx", "physical_tx"):
                    row.pop(key, None)
            source[0, 0, lane] = json.dumps(info)
        for package in f["packages"].values():
            manifest = json.loads(package["manifest"][()])
            cfg = json.loads(manifest["session"]["config"])
            cfg.pop("direction", None)
            cfg.pop("leg", None)
            manifest["session"]["config"] = json.dumps(cfg)
            package["manifest"][()] = json.dumps(manifest)
    meta = reader.describe(file, external=True)
    assert meta["groups"][gid]["direction"] == "DL"
    for signal in ("processed", "raw"):
        result = reader.read_slice(
            file,
            meta,
            reader.Slice(
                group_id=gid, signal=signal, processing={"template": signal == "raw"}
            ),
        )
        assert result["direction"] == "DL"
        assert result["coordinates"]["tx"] == result["provenance"]["arrival"]["tx"]
