"""Only verified, operator-selected local files may be replayed by a Hub reader."""

import hashlib
import sys

import pytest
from test_iq_frame_view import _mixed

from csi_lab import __main__, iq_replay
from csi_lab.app import create_app
from csi_lab.iq import inspect
from tools.acceptance.support import auth, client

FILES = "iq/replay/files"


def _offline(path):
    path.write_bytes(
        inspect(
            bytes(range(256)) * 32, "QI", 20_000_000, 2_462_000_000, None, True
        ).body
    )
    return path


def test_opt_in_only_and_app_cli(tmp_path, monkeypatch):
    with client(create_app(tmp_path / "empty")) as c:
        assert c.get(FILES).json() == {"items": []}
        assert c.get(FILES + "/" + "0" * 64).status_code == 404
    paths = [_offline(tmp_path / name) for name in ("样本.h5", "other.hdf5")]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "csi_lab",
            "--root",
            str(tmp_path / "cli"),
            "--iq-replay",
            str(paths[0]),
            "--iq-replay",
            str(paths[1]),
        ],
    )
    captured = []
    monkeypatch.setattr(
        __main__.uvicorn, "run", lambda app, **opts: captured.append(app)
    )
    __main__.main()
    assert list(captured[0].state.iq_files.values()) == paths[:1]
    with pytest.raises(ValueError):
        iq_replay.mounts([_offline(tmp_path / "raw.txt")])
    with pytest.raises(ValueError):
        iq_replay.mounts([tmp_path / "empty"])


def test_mixed_auth_each_lane_and_no_capture(tmp_path):
    path = _mixed(tmp_path).with_suffix(".h5")
    data = path.read_bytes()
    key = hashlib.sha256(data).hexdigest()
    detail = f"{FILES}/{key}"
    with client(create_app(tmp_path / "hub", "first", iq_files=[path])) as c:
        for url in (FILES, detail, detail + "/segments/0"):
            assert c.get(url).status_code == 401
        auth(c)
        before = c.get("projects").json()
        assert c.get(FILES).json() == {"items": [{"name": path.name, "sha256": key}]}
        assert c.post(FILES).status_code == 405
        report = c.get(detail)
        assert str(tmp_path.name) not in report.text
        assert "item_id" not in report.text
        summary = report.json()
        assert summary["same_event_verified"] and not summary["relative_fit_supported"]
        assert not summary["sample_sync_verified"]
        assert [x["model"] for x in summary["segments"]] == ["S31", "C5"]
        for i, seg in enumerate(summary["segments"]):
            lane = c.get(f"{detail}/segments/{i}").json()
            assert lane["verified"] and not lane["order_verified"]
            assert lane["sample_count"] == seg["sample_count"] == 179456
            assert lane["order"] == seg["order"]
            assert [e["id"] for e in seg["events"]] == ["A", "D1", "V", "D2", "B"]
            assert "raw" not in lane and lane["waveform"]
        assert c.get("projects").json() == before
    assert path.read_bytes() == data


def test_digest_pinned_errors_and_capacity(tmp_path):
    path = _offline(tmp_path / "data.h5")
    invalid = tmp_path / "invalid.h5"
    invalid.write_bytes(b"invalid")
    with client(create_app(tmp_path / "hub", iq_files=[path, invalid])) as c:
        urls = [FILES + "/" + x["sha256"] for x in c.get(FILES).json()["items"]]
        detail, broken = urls
        assert c.get(FILES + "/data.h5").status_code == 404
        assert c.get(broken).status_code == 409
        for i in [-1, 1]:
            assert c.get(f"{detail}/segments/{i}").status_code == 409
        gate = c.app.state.iq_slots
        with gate, gate:
            assert c.get(detail).status_code == 503
        assert c.get(detail).status_code == 200
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        for endpoint in (detail, detail + "/segments/0"):
            response = c.get(endpoint)
            assert response.status_code == 409
            assert str(tmp_path.name) not in response.text
        path.rename(tmp_path / "moved.h5")
        assert c.get(detail).status_code == 404
