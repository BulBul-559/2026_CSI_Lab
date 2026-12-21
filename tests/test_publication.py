import io
import json
import time
from hashlib import sha256

import h5py
import numpy as np
import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_recording import Bench

from csi_lab import matrix
from csi_lab.store import one, uid

hub = hub_fixture


def sample(b, decision):
    if hasattr(b, "pid"):
        b.req["previous_package_id"] = b.pid
    b.start()
    b.trigger()
    for r in "AB":
        b.push(r)
        b.end(r)
    b.drain()
    return checked(b.review(decision))


def start(hub, layout="by_rx_tx", strategy="manual", template=False):
    b = Bench(hub)
    if template:
        with b.store.transaction(True) as cx:
            cx.execute(
                """INSERT INTO session_device SELECT ?,device_id,'tx','A','A','usb',?
                FROM device WHERE firmware_id=2""",
                (b.session, json.dumps({"firmware_id": 2, "port": "S31"})),
            )
    sample(b, "rejected")
    no = b.pid
    review = sample(b, "accepted")
    with b.store.transaction() as cx:
        scene = one(
            cx,
            "SELECT scene_version_id FROM task JOIN job USING(job_id) WHERE task_id=?",
            b.task,
        )["scene_version_id"]
    spec = {
        "name": "课堂",
        "scene_version_id": scene,
        "target_role": "B",
        "roles": ["A", "B"],
        "plan_version_ids": [b.plan],
        "layout": layout,
        "recipe": {
            "processing": {"template": template},
            "strategy": strategy,
            "packet": 14 if strategy == "manual" else None,
        },
    }
    d = checked(hub.post("datasets", json=spec, headers=headers(uid())))
    path = "datasets/" + d["dataset_id"]
    assert not list((b.store.root / "exports").iterdir())
    assert checked(hub.get(path + "/candidates"))["total"] == 1
    assert (
        hub.post(
            path + "/selection-preview", json={"picks": [{"package_id": no}]}
        ).status_code
        == 409
    )
    p = checked(hub.post(path + "/selection-preview", json={"mode": "latest"}))
    m = checked(
        hub.put(
            path + "/selection",
            json={"mode": "latest", "preview_hash": p["preview_hash"]},
            headers=headers(uid(), 1),
        )
    )
    assert m["covered"] == 1 and m["missing_stations"] == 11
    v = checked(hub.post(path + "/validate", json={}))
    return b, path, review, v["validation_hash"]


def wait(hub, key):
    for _ in range(160):
        r = checked(hub.get("releases/" + key))
        if r["state"] not in ("queued", "running"):
            return r
        time.sleep(0.05)
    raise AssertionError(r)


@pytest.mark.parametrize(
    ("layout", "strategy", "shape"),
    [
        ("by_rx_tx", "manual", (12, 1, 2, 242)),
        ("independent", "sequence", (2, 100, 242)),
        ("by_rx_tx", "mean", (12, 1, 2, 242)),
    ],
)
def test_publish(hub, layout, strategy, shape):
    b, path, review, sha = start(hub, layout, strategy)
    args = {"validation_hash": sha}
    assert (
        hub.post(path + "/releases", json=args, headers=headers(uid(), 2)).status_code
        == 409
    )
    args.update(completeness="partial", note="阶段成果")
    release = checked(
        hub.post(path + "/releases", json=args, headers=headers(uid(), 2))
    )
    key = release["release_id"]
    obj = wait(hub, key)
    assert obj["state"] == "ready" and not obj["changed_reviews"]
    url = "releases/" + key
    view = checked(hub.post("views", json={"release_id": key}))
    gid = next(iter(view["groups"]))
    endpoint = "views/" + view["view_id"] + "/slice"
    processed = checked(
        hub.post(endpoint, json={"signal": "processed", "group_id": gid})
    )
    assert processed["provenance"]["package_id"] == b.pid
    assert processed["provenance"]["review"]["review_id"] == review["review_id"]
    raw = checked(
        hub.post(
            endpoint,
            json={"signal": "raw", "group_id": gid, "ranges": {"event": [12, 15]}},
        )
    )
    assert raw["shape"] == [3, 242]
    np.testing.assert_array_equal(
        np.array(raw["imag"]).reshape(3, -1)[:, 0], [12, 13, 14]
    )
    if layout == "by_rx_tx":
        assert (
            hub.post(
                endpoint,
                json={"signal": "processed", "group_id": gid, "indices": {"sample": 2}},
            ).status_code
            == 409
        )
    data = hub.get(url + "/file").content
    assert sha256(data).hexdigest() == obj["sha256"]
    chunk = hub.get(url + "/file", headers={"Range": "bytes=1-7"})
    assert chunk.status_code == 206 and chunk.content == data[1:8]
    with h5py.File(io.BytesIO(data)) as f:
        g = next(iter(f["groups"].values()))
        assert g["dataset/cfr"].shape == shape
        assert list(f["packages"]) == [b.pid]
        assert json.loads(f["manifest/descriptor"][()])["selected"] == 1
        assert g["frequency/frequencies_hz"].dtype == np.float64
        assert g["frequency/subcarrier_indices"].dtype == np.int32
        assert len(g["capture/events"]) == (2 if strategy == "manual" else 200)
        for channel in f["packages"][b.pid]["items"].values():
            assert channel["cfr_raw"].shape[1] == 242
            assert channel["source_index"].dtype == np.uint32
            assert channel["official_mask"][:].sum() == 100
        assert g["dataset/valid_mask"][:].sum() == (
            200 if strategy == "sequence" else 2
        )
        if strategy == "manual":
            np.testing.assert_array_equal(g["dataset/cfr"][0, 0], 1 + 13j)
            source = json.loads(g["capture/sources"][0, 0, 1])
            assert source["item"]["placement"]["xyz_m"] == [2.1, 3, 1]
            assert source["contributors"] == [13]
        elif strategy == "mean":
            np.testing.assert_allclose(g["dataset/cfr"][0, 0], 1 + 49.5j)
        else:
            np.testing.assert_array_equal(g["dataset/cfr"][:, 76], 1 + 76j)
    checked(b.review("rejected", review["review_id"]))
    assert checked(hub.get(url))["changed_reviews"] == [b.pid]
    assert hub.get(url + "/file").content == data
    assert hub.post(path + "/validate", json={}).status_code == 409


def test_failed_export_and_retry(hub, monkeypatch):
    from csi_lab import datasets, hdf

    b, path, _, sha = start(hub)

    def submit():
        return hub.post(
            path + "/releases",
            json={"validation_hash": sha, "completeness": "partial", "note": "测试"},
            headers=headers(uid(), 2),
        )

    with monkeypatch.context() as mp:
        mp.setattr(datasets, "space", lambda *_: False)
        assert submit().status_code == 409
    with monkeypatch.context() as mp:

        def fail(store, tmp, *args):
            tmp.write_bytes(b"incomplete")
            raise OSError("interrupted")

        mp.setattr(hdf, "export", fail)
        rid = checked(submit())["release_id"]
        assert wait(hub, rid)["state"] == "failed"
        assert hub.get(f"releases/{rid}/file").status_code == 409
    assert not list((b.store.root / "exports").iterdir())
    release = checked(submit())
    assert release["revision_no"] == 2
    assert wait(hub, release["release_id"])["state"] == "ready"


def test_revisions(hub):
    from csi_lab.archive import seal

    b, path, _, sha = start(hub)
    assert seal(b.store, b.key)["package_id"] == b.pid
    url = "packages/" + b.pid
    p = checked(hub.get(url))

    def post(suffix, payload, offset=0):
        return hub.post(
            url + suffix, json=payload, headers=headers(uid(), p["version"] + offset)
        )

    old = checked(hub.get(url + "/reviews"))["items"]
    assert post("/quality", {"first": 4, "reference": 1}).status_code == 422
    q = checked(post("/quality", {"first": 4, "last": 20, "reference": 10}))
    latest = checked(hub.get(url + "/quality"))["items"]
    assert len(latest) == 2 and {i["quality_id"] for i in latest} == set(
        q["quality_ids"]
    )
    for i in latest:
        m = i["metrics"]
        assert (m["first"], m["last"], m["reference"], m["count"]) == (4, 20, 10, 17)
    assert len(checked(hub.get(url + "/quality?history=true"))["items"]) == 4
    assert checked(hub.get(url + "/reviews"))["items"] == old
    note = checked(
        post("/annotations", {"role": "B", "xyz_m": [2.2, 3, 1], "note": "复测坐标"})
    )

    def publish(token):
        return hub.post(
            path + "/releases",
            json={"validation_hash": token, "completeness": "partial", "note": "样例"},
            headers=headers(uid(), 2),
        )

    assert publish(sha).status_code == 409
    new = checked(hub.post(path + "/validate", json={}))["validation_hash"]
    key = checked(publish(new))["release_id"]
    assert wait(hub, key)["state"] == "ready"
    view = checked(hub.post("views", json={"release_id": key}))
    with h5py.File(io.BytesIO(hub.get("releases/" + key + "/file").content)) as f:
        g = f["groups"][next(iter(view["groups"]))]
        source = json.loads(g["capture/sources"][0, 0, 1])
        assert source["item"]["placement"]["xyz_m"] == [2.2, 3, 1]
        assert source["arrival"]["rx"][1]["xyz_m"] == [2.2, 3, 1]
    assert checked(hub.get(url))["items"][1]["placement"]["xyz_m"] == [2.1, 3, 1]
    assert post("/annotations", {"note": "旧版本"}, 1).status_code == 409
    checked(
        post(
            "/annotations",
            {"prior_annotation_id": note["annotation_id"], "note": "已核对"},
            1,
        )
    )
    assert checked(hub.get("releases/" + key))["changed_annotations"] == [b.pid]


def test_10000():
    n = 10000
    for layout in ("by_rx_tx", "independent"):
        spec = {
            "layout": layout,
            "roles": ["B"],
            "recipe": {"strategy": "auto", "last": None, "first": 1},
        }
        tx = ["X", "Y", "Z"]
        opts = {
            str(i): {
                "location_id": i // 3,
                "group_id": "g",
                "station_id": i,
                "tx_site_id": tx[i % 3],
                "status": "accepted",
                "review_id": str(i),
                "target_count": 100,
            }
            for i in reversed(range(n * 3))
        }
        base = {
            "groups": {
                "g": {
                    "tx": dict.fromkeys(tx),
                    "targets": dict.fromkeys(range(n)),
                    "config": {"length": 490, "ltf": "auto", "center_hz": 2462000000},
                }
            },
            "stations": {i: {"required": True} for i in range(n * 3)},
            "spec": spec,
        }
        selected = {k: (k, 1) for k in opts}
        result = matrix.build(base, opts, selected)
        g = result["groups"]["g"]
        assert g["shape"] == ([n, 3, 242] if layout == "by_rx_tx" else [3 * n, 242])
        assert g["cells"][-1]["station_id"] == n * 3 - 1
        assert not result["missing_cells"] and not result["missing_stations"]
        del selected["2"]
        partial = matrix.build(base, opts, selected)
        assert partial["missing_stations"] == [2]
        assert partial["missing_cells"] == (
            [["g", 0, 1, "Z"]] if layout == "by_rx_tx" else []
        )
