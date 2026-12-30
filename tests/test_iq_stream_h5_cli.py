"""Test the bounded, offline ESR2 spool export and Hub replay together."""

import json

import pytest
from test_iq_stream import PAIRS, archive, frame

from csi_lab.app import create_app
from tools.acceptance import iq_stream, iq_stream_h5
from tools.acceptance.support import client


def test_offline_replay_of_gap_never_pads_or_publishes(tmp_path, capsys):
    folder = tmp_path / "stream"
    iq_stream.simulate(folder)
    before = {f: f.read_bytes() for f in folder.iterdir()}
    path = tmp_path / "gap.h5"
    result = iq_stream_h5.archive(folder)
    assert result["h5_roundtrip"] and not result["complete"]
    assert result["segments"] == 2 and result["gaps"] == 1 and result["simulated"]
    assert result["missing_pairs"] == PAIRS and result["purpose"] == "research"
    assert iq_stream_h5.main([str(folder), "--write", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == result
    data = path.read_bytes()
    assert iq_stream_h5.archive(folder, verify=path) == result
    with pytest.raises(FileExistsError):
        iq_stream_h5.archive(folder, write=path)
    assert path.read_bytes() == data
    assert before == {f: f.read_bytes() for f in folder.iterdir()}
    with client(create_app(tmp_path / "hub", iq_files=[path])) as c:
        initial = c.get("projects").json()
        files = "iq/replay/files"
        url = files + "/" + c.get(files).json()["items"][0]["sha256"]
        desc = c.get(url).json()
        assert desc["stream"]["simulated"] and not desc["stream"]["complete"]
        assert not desc["same_event_verified"] and not desc["sample_sync_verified"]
        assert [s["first_sample"] for s in desc["segments"]] == [0, 4 * PAIRS]
        assert all(s["gaps"] == [[3 * PAIRS, 4 * PAIRS]] for s in desc["segments"])
        for i, count in enumerate([3 * PAIRS, 2044 * PAIRS]):
            lane = c.get(f"{url}/segments/{i}").json()
            assert lane["sample_count"] == count and lane["verified"]
            assert not lane["order_verified"]
        assert c.get("projects").json() == initial


def test_no_known_endpoint_is_invented_or_misreported(tmp_path):
    p = tmp_path / "stream"
    writer = archive(p)
    writer.feed(frame(PAIRS))
    writer.finish()
    output = tmp_path / "unknown.hdf5"
    result = iq_stream_h5.archive(p, write=output)
    assert not any(
        result[k] for k in ("complete", "end_known", "start_known", "stop_confirmed")
    )
    assert result["missing_pairs"] == PAIRS and result["recorded_pairs"] == PAIRS
    with pytest.raises(ValueError):
        iq_stream_h5.archive(p, write=tmp_path / "unsupported.bin")
    with pytest.raises(ValueError):
        iq_stream_h5.archive(p, write=output, verify=output)
    raw = p / "samples.iq8"
    raw.write_bytes(b"changed" + raw.read_bytes()[7:])
    with pytest.raises(ValueError):
        iq_stream_h5.archive(p, verify=output)
    with pytest.raises(ValueError):
        iq_stream_h5.archive(p, write=tmp_path / "corrupt.h5")
    assert not (tmp_path / "corrupt.h5").exists()


def test_different_valid_exports_are_not_interchangeable(tmp_path, capsys):
    path = tmp_path / "first.h5"
    for i in range(2):
        folder = tmp_path / str(i)
        writer = archive(folder)
        writer.feed(frame(0, value=i + 1))
        writer.finish(expected_end=PAIRS)
        if not i:
            iq_stream_h5.archive(folder, write=path)
    with pytest.raises(ValueError):
        iq_stream_h5.archive(folder, verify=path)
    with pytest.raises(SystemExit):
        iq_stream_h5.main([str(folder), "--verify", str(path)])
    assert str(tmp_path.name) not in capsys.readouterr().err
