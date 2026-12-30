"""Offline ESR2 package reconstruction without the spool or a running Hub."""

import io
import json

import pytest
from test_iq_stream import archive, frame

from csi_lab.hardware.iq_stream import PAIRS, PAYLOAD, StreamArchive
from csi_lab.signal import iq_esr2_h5 as esr
from csi_lab.signal.iq_h5 import read_package, write_package


def files(folder, status):
    return (
        status,
        (folder / "index.jsonl").read_bytes(),
        (folder / "samples.iq8").read_bytes(),
    )


def roundtrip(source):
    manifest, parts = esr.package(*source)
    with io.BytesIO() as h5:
        write_package(h5, manifest, parts)
        restored, chunks = read_package(h5)
    assert restored == manifest and chunks == parts
    assert b"".join(data for data, _ in chunks) == source[2]
    return restored, chunks


@pytest.fixture
def gapped(tmp_path):
    folder = tmp_path / "stream"
    writer = archive(folder)
    for i, first in enumerate([17, 17 + PAIRS, 28 + 2 * PAIRS]):
        writer.feed(frame(first, value=i + 1))
    status = writer.finish(
        expected_end=33 + 3 * PAIRS,
        evidence={"simulated": True, "stop_confirmed": True, "token": "PRIVATE"},
    )
    status["path"] = "PRIVATE"
    return files(folder, status)


def test_unaligned_spans_have_original_offsets_and_all_real_gaps(gapped):
    manifest, parts = roundtrip(gapped)
    assert manifest["purpose"] == "research" and manifest["source"] == esr.SOURCE
    assert not {"state", "same_event_verified", "sample_sync_verified"}.intersection(
        manifest
    )
    assert manifest["reviews"] == [] and manifest["events"] == {"1": []}
    assert "PRIVATE" not in json.dumps([manifest, [m for _, m in parts]])
    assert esr.verify(manifest, parts) == {
        "recorded_pairs": 3 * PAIRS,
        "missing_pairs": 33,
        "longest_pairs": 2 * PAIRS,
        "gaps": 3,
        "start_known": False,
        "end_known": True,
        "complete": False,
        "simulated": True,
        "stop_confirmed": True,
    }
    for i, (raw, meta) in enumerate(parts):
        first = [17, 28 + 2 * PAIRS][i]
        assert meta["model"] == "S31" and not meta["order_verified"]
        assert (
            meta["first_sample"] == first and meta["first_time_us"] == 117 + first // 20
        )
        assert meta["byte_offset"] == i * 2 * PAYLOAD
        assert meta["valid_range"] == [0, len(raw) // 2]
        assert meta["gaps"] == [
            [0, 17],
            [17 + 2 * PAIRS, 28 + 2 * PAIRS],
            [28 + 3 * PAIRS, 33 + 3 * PAIRS],
        ]


@pytest.mark.parametrize("done", [True, False])
def test_unknown_tail_is_never_filled_or_credited(tmp_path, done):
    folder = tmp_path / "stream"
    writer = archive(folder)
    writer.feed(frame(0))
    terminal = {
        "status": "OK" if done else "CANCELLED",
        "sent": 1,
        "produced": PAIRS,
        "mac": "PRIVATE",
    }
    status = writer.finish(
        expected_end=PAIRS if done else None,
        error=None if done else "PRIVATE",
        evidence={"terminal": terminal, "stop_confirmed": True, "simulated": True},
    )
    m, parts = roundtrip(files(folder, status))
    assert "PRIVATE" not in json.dumps(m)
    q = esr.verify(m, parts)
    assert q["complete"] == q["end_known"] == done
    assert q["simulated"] and q["stop_confirmed"]
    assert parts[0][1]["gaps"] == [] and m["purpose"] == "research"
    for change in ({"sent": 2}, {"sent": 0}, {"status": "PRIVATE"}):
        status["evidence"]["terminal"] = {**terminal, **change}
        with pytest.raises(ValueError):
            esr.package(*files(folder, status))


@pytest.mark.parametrize("count", [128, 129])
def test_no_display_limit_truncation_or_unindexed_bytes(tmp_path, count):
    folder = tmp_path / "stream"
    writer = StreamArchive(folder, 7, order="QI", max_bytes=count * PAYLOAD)
    for i in range(count):
        writer.feed(frame((2 * i + 1) * PAIRS, value=i + 1))
    source = files(folder, writer.finish(expected_end=(2 * count + 1) * PAIRS))
    if count > 128:
        with pytest.raises(ValueError):
            esr.package(*source)
        return
    m, parts = roundtrip(source)
    assert esr.verify(m, parts)["gaps"] == 129
    for i, (_, meta) in enumerate(parts, 1):
        assert meta["segment_id"] == f"{i:04d}" and meta["order"] == "QI"
        assert len(meta["gaps"]) == 129


@pytest.mark.parametrize("limit", ["MAX_RAW", "MAX_INDEX", "MAX_SNAPSHOT_BYTES"])
def test_limits_are_strict_not_truncating(monkeypatch, gapped, limit):
    monkeypatch.setattr(esr, limit, 1)
    with pytest.raises(ValueError):
        esr.package(*gapped)


def test_reject_inconsistent_or_ambiguous_sources(gapped):
    status, index, raw = gapped
    for data in (b"", raw[1:], raw + b"X", b"X" + raw[1:]):
        with pytest.raises(ValueError):
            esr.package(status, index, data)
    for key in ("simulated", "stop_confirmed"):
        with pytest.raises(ValueError):
            esr.package({**status, "evidence": {key: 1}}, index, raw)
    for changed in (
        index.replace(b'"byte_offset":0', b'"byte_offset":1'),
        index.replace(b'"kind":', b'"kind":"gap","kind":', 1),
        index.replace(b'"first_time_us":117', b'"first_time_us":118'),
        b"\n".join(index.splitlines()[:-1]),
    ):
        with pytest.raises(ValueError):
            esr.package(status, changed, raw)


def test_rebuild_rejects_invalid_scope_timeline_and_changed_bytes(gapped):
    m, parts = roundtrip(gapped)
    for patch in (
        {"purpose": "formal"},
        {"same_event_verified": True},
        {"state": "accepted"},
        {"quality": {"1": {"complete": True}}},
        {"stream": {**m["stream"], "evidence": {}}},
    ):
        with pytest.raises(ValueError):
            esr.verify({**m, **patch}, parts)
    (raw, meta), second = parts
    for patch in (
        {"gaps": []},
        {"first_time_us": 0},
        {"order_verified": True},
        {"crc32": "invalid"},
    ):
        with pytest.raises(ValueError):
            esr.verify(m, [(raw, {**meta, **patch}), second])
    for changed in ([], parts[::-1], [second], [(b"X" + raw[1:], meta), second]):
        with pytest.raises(ValueError):
            esr.verify(m, changed)
