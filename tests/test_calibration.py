import io
import json

import h5py
import numpy as np
import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_plans import checked
from test_publication import start, wait

from csi_lab import calibration as cal
from csi_lab import hdf, processing, radio, reader
from csi_lab.http import Problem
from csi_lab.store import uid

hub = hub_fixture


@pytest.mark.parametrize("channel", [1, 6, 11])
def test_rotation(channel):
    cfg = radio.physical(radio.Option(channel=channel, mode_id=4))
    k, _ = processing.axis(cfg)
    factor = cal.checked(cfg, 2, k)[k + 122]
    assert len(factor) == 242 and np.array_equal(k, cal.K)
    z = np.exp(1j * np.arange(484).reshape(2, -1)).astype(np.complex64)
    y, _ = processing.process(z, k, processing.Options(template=True), factor)
    off, _ = processing.process(z, k, processing.Options())
    np.testing.assert_array_equal(z, off)
    np.testing.assert_allclose(abs(y), abs(z), atol=3e-7)
    np.testing.assert_allclose(y * factor.conj(), z, atol=3e-7)
    np.testing.assert_allclose(y[0] * y[1].conj(), z[0] * z[1].conj(), atol=3e-7)
    for field, val in [
        ("phy", "HT20"),
        ("channel", 157),
        ("mode_id", 1),
        ("bandwidth_hz", 40000000),
        ("ltf", "force_lltf"),
        ("fmt", 1),
        ("center_hz", 1),
    ]:
        with pytest.raises(Problem):
            cal.checked({**cfg, field: val}, 2)
    assert cal.mismatch(cfg, 0) and cal.mismatch(cfg, 2, k[::-1])


def test_missing_and_invalid(tmp_path, monkeypatch):
    src = cal.FILE.read_text()
    bad = tmp_path / "bad.csv"
    monkeypatch.setattr(cal, "FILE", bad)
    for raw in [
        None,
        src.splitlines()[0] + "\n-121,0,0,0,0\n",
        src.replace("-122,", "-121,"),
        src.rsplit(",", 1)[0] + ",0.5\n",
    ]:
        if raw is not None:
            bad.write_text(raw)
        with pytest.raises(Problem):
            cal.checked()


def publish(hub, path, token):
    result = checked(
        hub.post(
            path + "/releases",
            headers=headers(uid(), 2),
            json={"validation_hash": token, "completeness": "partial", "note": "校准"},
        )
    )
    return wait(hub, result["release_id"])


def test_embedded_only(hub, tmp_path, monkeypatch):
    b, path, _, token = start(hub, template=True)
    for opt in [
        {"package_id": b.pid},
        {"task_ids": [b.task]},
        {"session_id": b.session},
        {},
    ]:
        info = checked(hub.post("calibration/inspect", json=opt))
        assert info["entries"][0]["allowed"] and info["created_at"] is None
    r = publish(hub, path, token)
    assert r["state"] == "ready", r
    with h5py.File(
        io.BytesIO(hub.get("releases/" + r["release_id"] + "/file").content)
    ) as f:
        assert json.loads(f["processing/calibration"][()])["sha256"] == info["sha256"]
        np.testing.assert_array_equal(
            f["processing/" + b.pid + "/template_k"][:], cal.K
        )
    monkeypatch.setattr(cal, "FILE", tmp_path / "missing.csv")
    m = checked(hub.post("views", json={"release_id": r["release_id"]}))
    assert m["calibration"]["sha256"] == info["sha256"]
    point = checked(
        hub.post(
            "views/" + m["view_id"] + "/slice",
            json={
                "signal": "raw",
                "group_id": next(iter(m["groups"])),
                "ranges": {"event": [0, 1]},
                "processing": {"template": True},
            },
        )
    )
    assert point["shape"] == [1, 242]
    assert not checked(hub.post("calibration/inspect", json={"package_id": b.pid}))[
        "entries"
    ][0]["allowed"]


def test_offline_card_digest_and_legacy_coefficients(hub, tmp_path, monkeypatch):
    b, path, _, token = start(hub, template=True)
    release = publish(hub, path, token)
    assert release["state"] == "ready"
    copy = tmp_path / "offline.h5"
    copy.write_bytes(hub.get("releases/" + release["release_id"] + "/file").content)
    monkeypatch.setattr(cal, "FILE", tmp_path / "missing.csv")
    meta = reader.describe(copy, external=True)
    request = reader.Slice(
        group_id=next(iter(meta["groups"])),
        signal="raw",
        processing={"template": True},
        ranges={"event": [0, 1]},
    )
    expected = reader.read_slice(copy, meta, request)

    # A rotation can still have unit magnitude after its phase is changed.
    group_path = "processing/" + b.pid
    with h5py.File(copy, "r+") as f:
        correction = f[group_path + "/correction"]
        correction[0] = -correction[0]
    with pytest.raises(Problem, match="correction_sha256"):
        reader.read_slice(copy, meta, request)

    with h5py.File(copy, "r+") as f:
        correction = f[group_path + "/correction"]
        correction[0] = -correction[0]
        card = json.loads(f["processing/calibration"][()])
        card["sha256"] = "0" * 64
        f["processing/calibration"][()] = json.dumps(card)
    with pytest.raises(Problem, match="template_digest"):
        reader.describe(copy, external=True)

    # Even matching metadata must agree with the actual 242 saved rotations.
    with h5py.File(copy, "r+") as f:
        f["processing"].attrs["template_digest"] = card["sha256"]
    with pytest.raises(Problem, match="template_digest"):
        reader.read_slice(copy, reader.describe(copy, external=True), request)

    # Pre-card exports had only template_k and correction in the package.
    with h5py.File(copy, "r+") as f:
        del f["processing"].attrs["template_digest"]
        del f["processing/calibration"]
        del f[group_path].attrs["correction_sha256"]
    legacy = reader.describe(copy, external=True)
    assert legacy["calibration"] is None
    assert reader.read_slice(copy, legacy, request) == expected


def test_changed_during_export(hub, monkeypatch):
    _, path, _, token = start(hub, template=True)
    write = hdf.write_package
    modified = cal.checked().copy()
    modified[0] *= -1

    def change(*args):
        monkeypatch.setattr(cal, "load", lambda: (modified, ""))
        return write(*args)

    monkeypatch.setattr(hdf, "write_package", change)
    assert publish(hub, path, token)["state"] == "failed"
