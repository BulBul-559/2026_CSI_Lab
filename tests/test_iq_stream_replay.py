"""S31 replay consistency, independent of the UART, network and Hub."""

import json

import pytest
from test_iq_stream import archive, frame

from csi_lab.hardware.iq_stream import PAIRS, RATE
from csi_lab.hardware.iq_stream_replay import SpoolReader

TARGET = RATE // PAIRS * PAIRS


def receipt(status="OK"):
    evidence = {
        "protocol": "S31-ESR2-UART/1",
        "target": TARGET,
        "seconds": 1,
        "stop_confirmed": status is not None,
    }
    if status:
        evidence["terminal"] = {
            "status": status,
            "produced": TARGET if status == "OK" else 4 * PAIRS,
            "sent": TARGET // PAIRS if status == "OK" else 3,
            "elapsed_us": TARGET // 20 if status == "OK" else 150,
            "backlog": 1,
        }
    return evidence


def read(folder, report):
    with (folder / "index.jsonl").open("rb") as lines:
        reader = SpoolReader(report, lines, navigation=True)
    reader.feed((folder / "samples.iq8").read_bytes())
    return reader.finish()


@pytest.mark.parametrize("status", ["OK", "LEASE", "CANCELLED", None])
def test_valid_uart_partial_and_unconfirmed_stops(tmp_path, status):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    writer.feed(frame(2 * PAIRS))
    report = writer.finish(
        expected_end=TARGET if status == "OK" else None,
        error=None if status == "OK" else "interrupted",
        evidence=receipt(status),
    )
    result = read(folder, report)
    assert not result["complete"]
    assert result["end_known"] is (status == "OK")
    assert result["failed"] is (status != "OK")
    assert result.get("stop_confirmed", False) is (status is not None)
    assert result["navigation"]["end_pair"] == (TARGET if status == "OK" else 3 * PAIRS)
    assert result["missing_pairs"] == (TARGET - 2 * PAIRS if status == "OK" else PAIRS)


@pytest.mark.parametrize("status", ["OK", "LEASE", None])
def test_self_consistent_short_file_cannot_prove_a_full_uart_window(tmp_path, status):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    evidence = receipt(status)
    if status == "LEASE":
        evidence["terminal"].update(produced=0, sent=0)
    report = writer.finish(expected_end=PAIRS, evidence=evidence)
    assert report["complete"]
    with pytest.raises(ValueError):
        read(folder, report)


@pytest.mark.parametrize(
    "change",
    [
        {"target": TARGET + PAIRS},
        {"seconds": True},
        {"seconds": 2},
        {"stop_confirmed": 1},
        {"stop_confirmed": False},
        {"stop_requested": True},
        {"faults": {"archive": "interrupted"}},
        {"host": {"host_overflows": 1}},
        {"terminal": None},
        {"status": "DRAIN"},
        {"status": "CANCELLED"},
        {"produced": TARGET - PAIRS},
        {"sent": TARGET // PAIRS - 1},
        {"sent": True},
        {"elapsed_us": TARGET // 20 - 100001},
        {"backlog": 7},
    ],
)
def test_uart_window_counts_and_stop_must_match_known_end(tmp_path, change):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    evidence = receipt()
    if change.keys() <= evidence["terminal"].keys():
        evidence["terminal"].update(change)
    else:
        evidence.update(change)
    report = writer.finish(expected_end=TARGET, evidence=evidence)
    with pytest.raises(ValueError):
        read(folder, report)


@pytest.mark.parametrize(
    "change",
    [
        {"produced": 2 * PAIRS, "sent": 2},  # Last segment lies beyond production.
        {"produced": 4 * PAIRS + 1},
        {"produced": TARGET + PAIRS},
        {"sent": 1},
        {"sent": 5},
        {"status": "OK", "produced": TARGET, "sent": TARGET // PAIRS},
    ],
)
def test_uart_interrupted_counts_must_still_cover_observed_samples(tmp_path, change):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    writer.feed(frame(2 * PAIRS))
    evidence = receipt("LEASE")
    evidence["terminal"].update(change)
    report = writer.finish(error="interrupted", evidence=evidence)
    with pytest.raises(ValueError):
        read(folder, report)


@pytest.mark.parametrize("uart", [False, True])
def test_unknown_tail_never_implies_a_final_gap(tmp_path, uart):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(0))
    report = writer.finish(
        error="interrupted", evidence=receipt("LEASE") if uart else {}
    )
    assert read(folder, report)["missing_pairs"] == 0
    report.update(gaps=1, missing_pairs=PAIRS)
    gap = {"kind": "gap", "first_missing": PAIRS, "end_exclusive": 2 * PAIRS}
    with (folder / "index.jsonl").open("a") as index:
        index.write(json.dumps(gap))
    with pytest.raises(ValueError):
        read(folder, report)


def test_only_uart_requires_packet_aligned_gaps(tmp_path):
    folder = tmp_path / "spool"
    writer = archive(folder)
    writer.feed(frame(1))
    report = writer.finish(expected_end=TARGET)
    assert read(folder, report)["missing_pairs"] == TARGET - PAIRS
    report["evidence"] = receipt()
    with pytest.raises(ValueError):
        read(folder, report)
