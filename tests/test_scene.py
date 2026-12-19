import json
import struct
from pathlib import Path

import numpy as np
import pytest
from test_hub import create, headers
from test_hub import hub as hub_fixture

hub = hub_fixture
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


def upload(hub, name, blob, key):
    return hub.post("assets", files={"file": (name, blob)}, headers=headers(key))


def registration(unit, m):
    return {
        "source_unit": unit,
        "up_axis": "Z",
        "model_to_project": m,
        "check_lengths_m": [6.4, 12.3],
        "direction_check": "北向确认",
    }


def test_stl(hub):
    blob = bytes(80) + struct.pack(
        "<I12fH", 1, 0, 0, 1, 0, 0, 0, 6400, 0, 0, 0, 12300, 0, 0
    )
    key = upload(hub, "model.stl", blob, "asset").json()["asset_id"]
    tf = np.diag([0.001, 0.001, 0.001, 1.0])
    result = scene(hub, key, registration("mm", tf.tolist()))
    assert result.status_code == 201, result.text
    doc = hub.get(result.json()["url"].split("/api/v1/")[1]).json()
    assert np.allclose(
        np.asarray(doc["registration"]["project_to_model"]) @ tf, np.eye(4)
    )
    assert hub.get(f"assets/{key}/content").content == blob
    assert upload(hub, "bad.stl", blob[:-2], "bad").status_code == 422
    assert scene(hub, key, registration("mm", np.eye(4).tolist())).status_code == 422


def test_external_uri(hub):
    j = json.dumps(
        {
            "asset": {"version": "2.0"},
            "buffers": [{"uri": "file:///test"}],
            "meshes": [{}],
        }
    ).encode()
    j += bytes([32]) * (-len(j) % 4)
    blob = struct.pack("<4sIII4s", b"glTF", 2, 20 + len(j), len(j), b"JSON") + j
    assert upload(hub, "bad.glb", blob, "bad").status_code == 422


def test_planning(hub):
    sid = scene(hub).json()["scene_version_id"]
    url = f"scenes/{sid}/plan-preview"
    grid = {
        "kind": "grid",
        "corner_a_m": [4.4, 1, 1.2],
        "corner_b_m": [1, 3, 1.2],
        "step_xyz_m": [1, 0.8, None],
    }
    first = hub.post(url, json=grid).json()
    assert (
        first["first"] == [1, 3, 1.2]
        and first["count"] == 12
        and first["last"] == [4, 1.4, 1.2]
    )
    grid["corner_a_m"], grid["corner_b_m"] = grid["corner_b_m"], grid["corner_a_m"]
    assert first["points"] == hub.post(url, json=grid).json()["points"]
    grid["corner_b_m"][2] = 2.2
    assert hub.post(url, json=grid).status_code == 422
    grid["step_xyz_m"][2] = 0.5
    assert hub.post(url, json=grid).json()["count"] == 36
    grid.update(
        corner_a_m=[0, 0, 0], corner_b_m=[0.3, 0, 0], step_xyz_m=[0.1, None, None]
    )
    assert hub.post(url, json=grid).json()["count"] == 4
    path = {
        "kind": "polyline",
        "vertices_m": [[0, 0, 1], [0.6, 0, 1], [0.6, 0.7, 1]],
        "step_m": 0.5,
    }
    assert hub.post(url, json=path).json()["last"] == [0.6, 0.4, 1.0]
    csv = {
        "kind": "csv",
        "unit": "mm",
        "content": "code,x,y,z\nR7,0,300,1200\nR7,0,300,1200",
    }
    result = hub.post(url, json=csv).json()
    assert result["warnings"][0]["code"] == "REVISIT" and result["last"] == [
        0,
        0.3,
        1.2,
    ]
    csv["content"] += "\nR1,nan,2,3"
    assert hub.post(url, json=csv).json()["error"]["details"]["row"] == 4


def test_scale_and_transaction(hub):
    sid = scene(hub).json()["scene_version_id"]
    root = f"scenes/{sid}/"
    grid = {
        "kind": "grid",
        "corner_a_m": [0, 0, 1],
        "corner_b_m": [9.9, 9.9, 1],
        "step_xyz_m": [0.1, 0.1, None],
    }
    points = hub.post(root + "plan-preview", json=grid).json()["points"]
    assert len(points) == 10000 and points[-1]["xyz_m"] == [9.9, 9.9, 1]
    items = [
        {"code": p["code"], "xyz_m": p["xyz_m"], "reference": "天线中心"}
        for p in points
    ]
    assert (
        hub.post(
            root + "locations", json={"items": items[:1] * 2}, headers=headers("bad")
        ).status_code
        == 409
    )
    assert hub.get(root + "locations").json()["items"] == []
    result = hub.post(root + "locations", json={"items": items}, headers=headers("all"))
    assert result.status_code == 201, result.text
    visited = set()
    cursor = ""
    while cursor is not None:
        page = hub.get(
            root + "locations", params={"limit": 200, "cursor": cursor}
        ).json()
        visited.update(it["code"] for it in page["items"])
        cursor = page["next_cursor"]
    assert len(visited) == 10000


@pytest.mark.parametrize("suffix", ["", "_Zup"])
def test_local_room(hub, suffix):
    file = Path("rooms/room01/CSI_Lab_Room_01" + suffix + ".glb")
    if not file.exists():
        pytest.skip("local GLB not supplied")
    response = upload(hub, file.name, file.read_bytes(), "asset")
    assert response.status_code == 201, response.text
    transform = np.eye(4)
    if not suffix:
        transform[1:3, 1:3] = [[0, -1], [1, 0]]
    reg = registration("m", transform.tolist())
    if not suffix:
        reg["up_axis"] = "Y"
    result = scene(hub, response.json()["asset_id"], reg)
    assert result.status_code == 201, result.text
    assert (
        hub.get(response.json()["url"].split("/api/v1/")[1]).content
        == file.read_bytes()
    )
