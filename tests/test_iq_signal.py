"""IQ8 replay and independent raw archive contract. No demo checkout is needed."""

import io
import json
import zlib

import h5py
import numpy as np
import pytest

from csi_lab.signal.iq import decode_iq8, preview
from csi_lab.signal.iq_h5 import (
    read_capture,
    read_package,
    write_capture,
    write_package,
)
from csi_lab.signal.iq_receipt import parse_receipt, verify_capture

RATE = 20_000_000
CENTER = 2_462_000_000
C5 = (
    "IQ8CHAIN 4 step 25 ready 47008 64554 dma 64552 stop 4 cycles 2153591 "
    "missing 0 check 1 signature 1 bytes 32256 17920 primed 0 status ESP_OK crc "
)
RAW = b"\x80\x7f\xff\x03\x0a\xf0\x20\x10"
CRC = f"{zlib.crc32(RAW):08x}"


@pytest.mark.parametrize("tone", [25, -25])
@pytest.mark.parametrize("order", ["IQ", "QI"])
def test_mirror_and_frequency_reference(order, tone):
    x = 64 * np.exp(2j * np.pi * tone * np.arange(1024) / 256)
    iq = np.column_stack((x.real, x.imag)).round().astype("i1")
    raw = (iq if order == "IQ" else iq[:, ::-1]).tobytes()
    np.testing.assert_array_equal(decode_iq8(raw, order), iq)
    result = preview(raw, RATE, order)
    json.dumps(result, allow_nan=False)
    spec, stft = result["spectrum"], result["stft"]
    peak = tone * RATE / 256
    assert spec["freq_hz"][np.argmax(spec["dbfs"])] == pytest.approx(peak)
    assert max(spec["dbfs"]) == pytest.approx(-6.02, abs=0.1)
    assert len(stft["time_ms"]) == len(stft["dbfs"])
    assert all(
        stft["freq_hz"][np.argmax(row)] == pytest.approx(peak) for row in stft["dbfs"]
    )
    mirror = preview(raw, RATE, order[::-1])["spectrum"]
    assert mirror["freq_hz"][np.argmax(mirror["dbfs"])] == pytest.approx(-peak)


@pytest.mark.parametrize(
    "raw,order,rate",
    [
        (b"", "IQ", RATE),
        (b"123", "IQ", RATE),
        (RAW, "iq", RATE),
        (RAW, "QI", 0),
        (RAW, "IQ", True),
        (RAW, "IQ", 1.3),
    ],
)
def test_bad_preview_input(raw, order, rate):
    with pytest.raises(ValueError):
        preview(raw, rate, order)


def test_single_pair_silence_and_edge_clipping_are_advisory():
    result = preview(bytes(2), RATE, "QI")
    json.dumps(result, allow_nan=False)
    assert result["sample_count"] == 1
    assert result["quality"]["warnings"]
    raw = b"\0\0" * 49_152 + b"\x01\x80" + b"\x10\x10" * 49_151
    result = preview(raw, RATE, "IQ")
    assert min(result["waveform"]["q_min"]) == -128
    assert result["quality"]["clipped_pairs"] == 1
    assert result["quality"]["power_jump_ranges"] == [[49152, 49280]]
    assert len(result["waveform"]["time_ms"]) <= 768
    assert len(result["stft"]["time_ms"]) <= 128


@pytest.mark.parametrize("staged", ["", "staged 1 1600 14 2304 "])
def test_both_c5_receipt_layouts(staged):
    header = C5.replace("status", staged + "status") + CRC
    assert verify_capture(RAW, header + "\r\n", 4, RATE)["crc32"] == CRC
    for old, new in [
        ("missing 0", "missing 1"),
        ("signature 1", "signature 0"),
        ("check 1", "check 0"),
        ("ESP_OK", "ESP_FAIL"),
        ("stop 4", "stop 0"),
        ("primed 0", "signature 1"),
        ("IQ8CHAIN 4", "IQ8CHAIN 3"),
    ]:
        with pytest.raises(ValueError):
            verify_capture(RAW, header.replace(old, new), 4, RATE)
    for bad in (RAW[:-1], RAW + RAW, RAW[::-1]):
        with pytest.raises(ValueError):
            verify_capture(bad, header, 4, RATE)


def test_s31_diagnostic_is_not_a_payload():
    hdr = "DATA 8257536 2f9be7c1 4096 1 412780 8255490"
    assert parse_receipt(hdr, 8257536, RATE)["board"] == "S31"
    with pytest.raises(ValueError):
        verify_capture(b"", hdr, 8257536, RATE)
    for invalid in (
        hdr.replace("4096", "1"),
        hdr.replace(" 1 ", " 7 "),
        hdr.replace("412780", "400000"),
        hdr.replace("8255490", "1"),
        hdr.replace("2f9be7c1", "oops"),
        "ERR DMA_SEQUENCE 1 1 0",
        hdr + "\n" + hdr,
        "",
    ):
        with pytest.raises(ValueError):
            parse_receipt(invalid, 8257536, RATE)


def test_roundtrip_qi_and_corruption(tmp_path):
    path = tmp_path / "iq.h5"
    write_capture(
        path,
        RAW,
        rate_hz=RATE,
        order="QI",
        center_hz=CENTER,
        metadata={"source": "listen", "bs": []},
    )
    raw, meta = read_capture(path)
    assert raw == RAW and meta["order"] == "QI" and meta["bs"] == []
    assert meta["crc32"] == CRC and meta["order_verified"] is False
    assert meta["quality"] == preview(raw, RATE, "QI")["quality"]
    with h5py.File(path, "r+") as h5:
        data = h5["packages/1/items/1/rounds/1/segments/1/raw"]
        assert data.shape == (4, 2) and data[0].tolist() == [-128, 127]
        data[0, 0] = 12
    with pytest.raises(ValueError, match="摘要"):
        read_capture(path)


def test_numeric_rounds_follow_capture_order_without_renaming_ids():
    path = io.BytesIO()
    base = {
        "rate_hz": RATE,
        "center_hz": CENTER,
        "order": "QI",
        "item_id": "rx",
        "segment_id": "x",
    }
    ids = ["10", "1", "100", "ref", "02", "2", "3"]
    write_package(
        path,
        {"package_id": "P", "source": "listen"},
        [(RAW, {**base, "round_id": rid}) for rid in ids],
    )
    _, parts = read_package(path)
    assert [m["round_id"] for _, m in parts] == [
        "1",
        "02",
        "2",
        "3",
        "10",
        "100",
        "ref",
    ]


def test_multi_receiver_rounds_segments_restore_without_padding():
    manifest = {
        "package_id": "P",
        "source": "scheduled",
        "quality": {"complete": False},
        "reviews": [{"note": "复采"}],
        "events": {"a": [{"tx": "BS1"}, {"tx": "BS2"}], "b": []},
    }
    base = {
        "rate_hz": RATE,
        "center_hz": CENTER,
        "order": "IQ",
        "round_id": "a",
        "item_id": "r1",
        "segment_id": "x",
        "gaps": [[4, 9]],
        "ue": [1, 2, 3],
    }
    other = {**base, "item_id": "r2", "gaps": []}
    parts = [
        (RAW, {**base, "segment_id": "y", "first_sample": 9, "valid_range": [1, 3]}),
        (RAW, other),
        (RAW, {**other, "round_id": "b"}),
        (RAW, base),
    ]
    path = io.BytesIO()
    write_package(path, manifest, parts)
    result, data = read_package(path)
    assert result == manifest
    assert [raw for raw, _ in data] == [RAW] * 4
    assert [m["first_sample"] for _, m in data] == [0, 9, 0, 0]
    assert data[1][1]["gaps"] == [[4, 9]] and data[1][1]["valid_range"] == [1, 3]
    with pytest.raises(ValueError, match="多段"):
        read_capture(path)
    for update in (
        {"segment_id": "x"},
        {"first_sample": 3},
        {"first_sample": 10},
        {"valid_range": [-1, 3]},
        {"item_id": "../foo"},
    ):
        with pytest.raises(ValueError):
            write_package(
                io.BytesIO(), manifest, [(RAW, base), (RAW, {**parts[0][1], **update})]
            )


def test_unrelated_schema_rejected():
    target = io.BytesIO()
    with h5py.File(target, "w") as h5:
        h5.attrs["kind"] = "csi"
    with pytest.raises(ValueError, match="iq-h5/1"):
        read_capture(target)
