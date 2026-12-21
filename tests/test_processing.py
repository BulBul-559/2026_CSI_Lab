import numpy as np
import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_recording import Bench

from csi_lab.http import Problem
from csi_lab.processing import Options, Recipe, axis, process, quality, represent
from csi_lab.store import uid

hub = hub_fixture


def test_rotation():
    k = np.r_[-122:-1, 2:123]
    h = np.exp(0.5j * np.arange(100)[:, None]) * (np.cos(k * 0.03) + 2)
    assert min(quality(h, k)["curve"]) > 1 - 1e-12
    h[-1, :40] *= -1
    assert quality(h, k)["curve"][-1] < 0.95
    h[0] = 0
    assert quality(h, k)["reason"]
    with pytest.raises(Problem):
        process(h, k, Options(align=True))


def test_processing():
    cfg = {"length": 490, "ltf": "auto", "center_hz": 2462000000}
    k, hz = axis(cfg)
    assert len(k) == 242 and hz[-1] == 2462000000 + 122 * 78125
    h = np.exp(1j * (0.07 * k + np.arange(6)[:, None])) * 15
    original = h.copy()
    z, d = process(h, k, Options(align=True, slope=True, normalize=True))
    np.testing.assert_allclose(z, 1, atol=1e-6)
    np.testing.assert_allclose(d["slope_rad"], 0.07)
    np.testing.assert_allclose(
        process(h, k, Options(slope=True))[0][:, 0],
        15 * np.exp(1j * np.arange(6)),
        atol=1e-6,
    )
    np.testing.assert_array_equal(h, original)
    with pytest.raises(Problem):
        process(h, k, Options(template=True))
    out, src = represent({"A": h, "B": z}, Recipe())
    assert src["indices"] == [0]
    h[0, :120] *= -1
    out, src = represent({"A": h, "B": z}, Recipe())
    assert src["indices"] == [1]
    out, src = represent({"A": h}, Recipe(strategy="mean"))
    np.testing.assert_allclose(out["A"][0], h.mean(axis=0), atol=1e-6)
    assert sum(src["weights"]) == pytest.approx(1)


def test_review_quality(hub):
    b = Bench(hub)
    b.start()
    b.trigger()
    for role in "AB":
        b.push(role)
        b.end(role)
    group = b.drain()
    path = "packages/" + b.pid
    preview = checked(
        hub.post(
            path + "/preview",
            json={"strategy": "manual", "packet": 36, "first": 30, "last": 55},
        )
    )
    assert preview["event"]["seq"] == 35 and preview["choice"]["indices"] == [6]
    assert preview["links"]["A"]["result"] == preview["links"]["A"]["raw"]
    assert preview["links"]["B"]["raw"]["q"] == [35] * 242
    preview = checked(
        hub.post(
            path + "/preview",
            json={"strategy": "mean", "processing": {"align": True, "normalize": True}},
        )
    )
    assert preview["event"] is None and len(preview["contributors"]) == 100
    assert (
        hub.post(
            path + "/preview", json={"basis": "item_valid", "roles": ["A", "B"]}
        ).status_code
        == 422
    )
    assert (
        hub.post(path + "/preview", json={"strategy": "auto", "first": 100}).status_code
        == 422
    )
    q = checked(hub.get(path + "/quality"))
    assert q["selected"] == 100 and len(q["items"]) == 2
    assert q["window_continuity"]["selected"] == 100
    assert q["window_continuity"]["missing"] == 0
    for report in q["items"]:
        assert report["metrics"]["correlation"]["p05"] == pytest.approx(1)
    bad = hub.post(
        path + "/reviews",
        headers=headers(uid(), group["version"]),
        json={
            "decision": "accepted",
            "evidence": {i: "ok" for i in b.items.values()},
            "quality_ids": {"wrong": "test"},
        },
    )
    assert bad.status_code == 409
    checked(b.review("accepted"))
    assert len(checked(hub.get(path + "/reviews"))["items"][0]["quality_ids"]) == 2
