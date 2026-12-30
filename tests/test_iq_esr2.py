"""Offline S31 long replay. No sockets, ESP, or writes to the data catalog."""

import asyncio
import hashlib
import io
import json
from pathlib import Path

import pytest
from test_hub import hub as hub_fixture
from test_iq_stream import archive, frame
from test_iq_stream_report import fixture as stream_trial

from csi_lab.hardware.iq_stream import CENTER, PAIRS, PAYLOAD, RATE, StreamArchive
from csi_lab.hardware.iq_stream_replay import PREVIEW_PAIRS, SpoolReader, benchmark
from csi_lab.iq_esr2 import MAX_INDEX, MAX_PACKETS, MAX_RAW, MAX_REPORT, _receive
from tools.acceptance.iq_stream import simulate
from tools.acceptance.iq_stream_load import audit
from tools.acceptance.support import auth, client

hub = hub_fixture
RUNS = Path(__file__).resolve().parents[3] / "demo/esp_sdr/runs"
ROUTE = "iq/esr2/replay"
HEADERS = {"Content-Type": "application/octet-stream"}
MIB = 1_048_576


def send(hub, kind, data, **params):
    return hub.post(
        ROUTE, params={"kind": kind, **params}, headers=HEADERS, content=data
    )


def bundle(hub, metadata, index, raw):
    return send(
        hub,
        "spool",
        metadata + index + raw,
        status_bytes=len(metadata),
        index_bytes=len(index),
    )


def files(folder):
    return [
        (folder / name).read_bytes()
        for name in ("status.json", "index.jsonl", "samples.iq8")
    ]


def navigation(raw, spans, end):
    return {
        "spans": spans,
        "end_pair": end,
        "block_bytes": MIB,
        "sha256_blocks": [
            hashlib.sha256(raw[i : i + MIB]).hexdigest()
            for i in range(0, len(raw), MIB)
        ],
    }


def report():
    info = {"frequency": CENTER, "protocol": 2, "product": "ESP-SDR RX", "rate": RATE}
    return {
        "start_status": {**info, "transport": "ethernet", "epoch": 9},
        "stop_status": {**info, "transport": "idle", "epoch": 10},
        "frequency_hz": CENTER,
        "sample_rate_sps": RATE,
        "epoch": 9,
        "bits_per_component": 8,
        "unique_packets": 3,
        "packets_received": 4,
        "received_iq_bytes": 3 * PAYLOAD,
        "sample_gaps": 1,
        "overlapping_packets": 0,
        "missing_sample_pairs_between_packets": 5,
        "duplicate_packets": 1,
        "out_of_order_arrivals": 1,
        "longest_start_sample": 0,
        "first_sample": 0,
        "last_packet_first_sample": 2 * PAIRS + 5,
        "longest_contiguous_sample_pairs": 2 * PAIRS,
        "longest_contiguous_seconds": 2 * PAIRS / RATE,
        "board_dropped_sample_pairs": {
            "capture_overruns": 0,
            "ring_drops": 1,
            "transport_drops": 3,
        },
        "host": "do-not-echo",
    }


def test_local_scope_and_limits(hub):
    blob = json.dumps(report()).encode()
    other = client(hub.app)
    assert send(other, "report", blob).status_code == 401
    code = hub.post(
        "access/invitations", json={"name": "手机", "kind": "client"}
    ).json()["code"]
    auth(other, code, "pair")
    assert send(other, "report", blob).status_code == 403
    assert bundle(other, blob, b"", b"").status_code == 403
    for change, status in [
        ({"X-CSRF-Token": "bogus"}, 403),
        ({"X-Operator-ID": "stale"}, 409),
        ({"Content-Type": "text/plain"}, 415),
    ]:
        assert (
            hub.post(
                ROUTE + "?kind=report", content=blob, headers={**HEADERS, **change}
            ).status_code
            == status
        )
    for kind, cap in [
        ("report", MAX_REPORT),
        ("packets", MAX_PACKETS),
        ("spool", MAX_RAW),
    ]:
        res = hub.post(
            ROUTE,
            params={"kind": kind},
            headers={**HEADERS, "Content-Length": str(cap + 1)},
            content=blob,
        )
        assert res.status_code == 413
    assert (
        send(
            hub, "spool", blob, status_bytes=len(blob), index_bytes=MAX_INDEX + 1
        ).status_code
        == 422
    )
    gate = hub.app.state.iq_slots
    with gate, gate:
        assert send(hub, "report", blob).status_code == 503


def test_report_without_raw_bytes_is_statistics_only(hub):
    source = report()
    response = send(hub, "report", json.dumps(source).encode())
    assert response.status_code == 200 and "do-not-echo" not in response.text
    data = response.json()
    assert data["missing_pairs"] == 5 and data["longest_pairs"] == 2 * PAIRS
    assert not data["complete"] and not data["end_known"] and "preview" not in data
    assert "navigation" not in data and "transport" not in data
    assert data["board_drops"]["ring_drops"] == 1
    for invalid in [
        b"not json",
        b"[]",
        b"[" * 5000,
        json.dumps({**source, "epoch": True}).encode(),
        json.dumps({**source, "received_iq_bytes": 0}).encode(),
    ]:
        assert send(hub, "report", invalid).status_code == 422


@pytest.mark.parametrize(
    "folder,name,gaps,seconds",
    [
        ("rj45-1216", "20", 397, 15.031968),
        ("rj45-1216", "40", 1533, 3.3272736),
        ("rj45-1216", "40b", 84, 14.702268),
        ("s31-gigabit-20261204-203751", "10s", 879, 6.4756944),
        ("s31-gigabit-20261204-203751", "60s", 1046, 24.2552352),
        ("s31-gigabit-20261204-203751", "180s", 53, 36.5229312),
    ],
)
def test_original_history(folder, name, gaps, seconds):
    path = RUNS / folder / (name + ".json")
    if not path.exists():
        pytest.skip("外部历史实验记录未包含在独立安装包中")
    data = benchmark(path.read_bytes())
    assert data["gaps"] == gaps and data["longest_pairs"] / data["rate_hz"] == seconds
    assert not data["complete"] and not data["end_known"]
    if name == "180s":
        assert (
            data["missing_pairs"] == 6879264
            and data["recorded_pairs"] == 5348738 * PAIRS
        )


def test_spool_digest_boundaries_and_metadata_tampering(hub, tmp_path):
    folder = tmp_path / "spool"
    simulate(folder)
    meta, index, raw = files(folder)
    response = bundle(hub, meta, index, raw)
    assert response.status_code == 200, response.text[:150]
    data = response.json()
    assert data["simulated"] and not data["complete"]
    assert "transport" not in data
    assert (
        data["gap_ranges"] == [[3 * PAIRS, 4 * PAIRS]]
        and data["longest_start"] == 4 * PAIRS
    )
    sample = raw[3 * PAYLOAD : 3 * PAYLOAD + 2 * PREVIEW_PAIRS]
    assert data["preview"]["sha256"] == hashlib.sha256(sample).hexdigest()
    assert 2 * MIB < len(raw) < 3 * MIB
    assert data["navigation"] == navigation(
        raw, [[0, 3 * PAIRS], [4 * PAIRS, 2048 * PAIRS]], 2048 * PAIRS
    )
    reader = SpoolReader(json.loads(meta), io.BytesIO(index))
    for i in range(0, len(raw), 8191):
        reader.feed(raw[i : i + 8191])
    assert reader.finish()["missing_pairs"] == PAIRS and reader.window == sample
    assert "navigation" not in reader.finish()
    assert bundle(hub, meta, index, raw[:-1]).status_code == 422
    assert bundle(hub, meta, index, b"xx" + raw[2:]).status_code == 422
    assert (
        bundle(
            hub, meta, index.replace(b'"byte_offset":0', b'"byte_offset":1'), raw
        ).status_code
        == 422
    )
    fake = json.dumps({**json.loads(meta), "complete": True}).encode()
    assert bundle(hub, fake, index, raw).status_code == 422
    fake = json.dumps({**json.loads(meta), "sha256": "0" * 64}).encode()
    for header, samples in [(fake, raw), (meta, raw[:-1] + bytes([raw[-1] ^ 1]))]:
        response = bundle(hub, header, index, samples)
        assert response.status_code == 422 and "navigation" not in response.text


def test_compact_hashes_ignore_upload_and_sample_boundaries(tmp_path):
    folder = tmp_path / "fragmented"
    simulate(folder)
    meta, index, raw = files(folder)
    prefix = meta + index

    class Upload:
        async def stream(self):
            yield prefix[:1]
            yield prefix[1:-3]
            yield prefix[-3:] + raw[:7]
            yield raw[7 : MIB - 1]
            yield b""
            yield raw[MIB - 1 : MIB + 1]
            yield raw[MIB + 1 : -1]
            yield raw[-1:]

    data = asyncio.run(
        _receive(
            Upload(), len(prefix) + len(raw), "spool", None, len(meta), len(prefix)
        )
    )
    assert data["navigation"] == navigation(
        raw, [[0, 3 * PAIRS], [4 * PAIRS, 2048 * PAIRS]], 2048 * PAIRS
    )


def test_exact_block_boundary_does_not_append_an_empty_digest(tmp_path):
    # The smallest common multiple of the 1344-byte wire payload and 1 MiB.
    # Reuse one in-memory block for this synthetic 21 MiB stream.
    block = bytes(range(256)) * (MIB // 256)
    total = 21 * MIB // 2
    digest = hashlib.sha256()
    for _ in range(21):
        digest.update(block)
    folder = tmp_path / "single"
    writer = archive(folder)
    writer.feed(frame(0))
    status = writer.finish(expected_end=PAIRS)
    status.update(
        recorded_pairs=total,
        longest_pairs=total,
        expected_end=total,
        sha256=digest.hexdigest(),
    )
    item = json.loads((folder / "index.jsonl").read_bytes())
    item["end_exclusive"] = total
    reader = SpoolReader(status, [json.dumps(item)], navigation=True)
    for _ in range(21):
        reader.feed(block)
    result = reader.finish()["navigation"]
    assert result["sha256_blocks"] == [hashlib.sha256(block).hexdigest()] * 21
    assert result["spans"] == [[0, total]] and reader.finish()["navigation"] == result


@pytest.mark.parametrize("end", [None, 2 * PAIRS + 3])
def test_empty_stream_does_not_fabricate_data_or_tail(hub, tmp_path, end):
    folder = tmp_path / "empty"
    archive(folder).finish(expected_end=end)
    response = bundle(hub, *files(folder))
    assert response.status_code == 200
    result = response.json()
    assert result["navigation"] == navigation(b"", [], end or 0)
    assert "preview" not in result and result["failed"]
    assert result["end_known"] is (end is not None)


def test_full_span_map_survives_legacy_gap_detail_limit(hub, tmp_path):
    folder = tmp_path / "sparse"
    writer = StreamArchive(folder, 7, order="QI", max_bytes=32 * PAYLOAD, window=1)
    spans = []
    for n in range(32):
        first = 2 + n * (PAIRS + 1)
        writer.feed(frame(first, value=n))
        spans.append([first, first + PAIRS])
    end = spans[-1][1] + 5
    writer.finish(expected_end=end)
    status, index, raw = files(folder)
    result = bundle(hub, status, index, raw).json()
    assert result["gaps"] == 33 and len(result["gap_ranges"]) == 24
    assert result["navigation"] == navigation(raw, spans, end)
    lines = index.splitlines()
    item = json.loads(lines[-2])
    assert item["kind"] == "segment"
    for field in ("byte_offset", "first_time_us", "first_sample", "end_exclusive"):
        lines[-2] = json.dumps({**item, field: item[field] + 1}).encode()
        response = bundle(hub, status, b"\n".join(lines), raw)
        assert response.status_code == 422 and "navigation" not in response.text


def test_interrupted_stream_and_unknown_tail(hub, tmp_path):
    folder = tmp_path / "stopped"
    writer = archive(folder)
    writer.feed(frame(PAIRS))
    writer.finish(error="internal details")
    response = bundle(hub, *files(folder))
    assert response.status_code == 200 and "internal details" not in response.text
    data = response.json()
    assert data["failed"] and not data["start_known"] and not data["end_known"]
    assert data["missing_pairs"] == PAIRS and data["preview"]["sample_count"] == PAIRS
    assert data["navigation"] == navigation(
        files(folder)[2], [[PAIRS, 2 * PAIRS]], 2 * PAIRS
    )


@pytest.mark.parametrize("terminal", ["OK", "LEASE", None])
@pytest.mark.parametrize("generation", ["missing", "legacy", "worker"])
def test_uart_spool_only_exposes_verified_transport_counts(
    hub, tmp_path, terminal, generation
):
    folder = stream_trial(tmp_path / "trial", (0, 2), end=terminal) / "stream"
    meta, index, raw = files(folder)
    doc = json.loads(meta)
    evidence = doc["evidence"]
    if generation == "missing":
        del evidence["host"]
    elif generation == "legacy":
        evidence["host"] = {"foreign_packets": 0, "host_overflows": 0}
    else:
        evidence["host"]["private_note"] = "private worker path"
    evidence["device"]["private_note"] = "private device"
    response = bundle(hub, json.dumps(doc).encode(), index, raw)
    assert response.status_code == 200, response.text[:100]
    assert "private" not in response.text
    data = response.json()
    measured = generation == "worker"
    assert data["transport"] == {
        "target_packets": RATE // PAIRS,
        "submitted_packets": {"OK": RATE // PAIRS, "LEASE": 3, None: None}[terminal],
        "stored_packets": 2,
        "terminal_status": terminal,
        "received_packets": 2 if measured else None,
        "enqueued_packets": 2 if measured else None,
        "processed_packets": 2 if measured else None,
        "queue_peak_packets": 2 if measured else None,
        "queue_capacity_packets": 128 if measured else None,
        "overflow_packets": 0 if measured else None,
    }
    assert not data["complete"] and data["end_known"] is (terminal == "OK")
    assert data.get("stop_confirmed", False) is (terminal is not None)
    assert data["failed"] is (terminal != "OK")
    assert data["navigation"]["end_pair"] == (
        RATE // PAIRS * PAIRS if terminal == "OK" else 3 * PAIRS
    )


def test_uart_failed_host_preserves_known_overflow_and_unknown_end(hub, tmp_path):
    folder = stream_trial(tmp_path / "cut", (0, 2), end=None) / "stream"
    path = folder / "status.json"
    doc = json.loads(path.read_bytes())
    host = doc["evidence"]["host"]
    host.update(received_packets=4, host_overflows=1, overflow_packets=2)
    path.write_text(json.dumps(doc), encoding="utf-8")
    data = bundle(hub, *files(folder)).json()
    assert data["failed"] and not data["complete"] and not data["end_known"]
    assert data["transport"]["submitted_packets"] is None
    assert data["transport"]["stored_packets"] == 2
    assert (
        data["transport"]["overflow_packets"]
        == audit(folder)["host"]["overflow_packets"]
        == 2
    )
    # An interrupted capture cannot explain more stored packets than feeds.
    host.update(processed_packets=1, unprocessed_packets=1)
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert bundle(hub, *files(folder)).status_code == 422
    with pytest.raises(ValueError):
        audit(folder)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("schema", "unknown"),
        ("schema", None),
        ("queue_peak_packets", 3),
        ("queue_capacity_packets", 1),
        ("received_packets", 4),
        ("processed_packets", True),
        ("overflow_packets", -1),
        ("receive_span_us", None),
        ("processing_span_us", "private"),
        ("drain_complete", False),
        ("reorder_abandoned_packets", 1),
    ],
)
def test_api_and_load_reject_inconsistent_uart_worker_receipts(hub, tmp_path, key, bad):
    folder = stream_trial(tmp_path / "bad", (0, 2)) / "stream"
    path = folder / "status.json"
    doc = json.loads(path.read_bytes())
    host = doc["evidence"]["host"]
    if bad is None:
        del host[key]
    else:
        host[key] = bad
    path.write_text(json.dumps(doc), encoding="utf-8")
    response = bundle(hub, *files(folder))
    assert response.status_code == 422 and "private" not in response.text
    with pytest.raises(ValueError):
        audit(folder)


def test_packet_reassembly_contiguous_preview(hub):
    raw = b"".join(frame(i * PAIRS, value=i + 1) for i in [0, 3, 2, 2, 4])
    response = send(hub, "packets", raw, order="QI")
    assert response.status_code == 200, response.text[:150]
    data = response.json()
    assert data["reordered"] == data["duplicates"] == 1
    assert "navigation" not in data and "transport" not in data
    assert data["gap_ranges"] == [[PAIRS, 2 * PAIRS]]
    assert (
        not data["end_known"]
        and not data["complete"]
        and data["preview"]["order"] == "QI"
    )
    assert data["preview"]["sample_count"] == 3 * PAIRS
    assert send(hub, "packets", raw).status_code == 422
    for damaged in [raw[1:], b"bad!" + raw[4:], raw + frame(0, value=50)]:
        assert send(hub, "packets", damaged, order="IQ").status_code == 422
