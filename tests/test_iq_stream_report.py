"""Synthetic, bounded ESR2 receipts. No NICs, hardware or live services."""

import json
from dataclasses import asdict

import pytest

from csi_lab.hardware.iq_mode import ModeInfo, ModeResult, ModeTarget, ModeTransaction
from csi_lab.hardware.iq_stream import CENTER, HEADER, PAIRS, PAYLOAD, RATE
from csi_lab.hardware.iq_stream_bench import _BoundedStream
from tools.acceptance import iq_stream_report as report

PACKETS = RATE // PAIRS
TARGET = PACKETS * PAIRS
MAC = "020000000001"
PEER = "020000000002"


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def fixture(
    directory, packets=(1, 2, 4, PACKETS - 1), *, end="OK", legacy=False, isolated=False
):
    plan = {
        "profile": "s31-esr2-bench",
        "model": "S31",
        "stream_bench": True,
        "sync_bench": False,
        "mac": MAC,
        "nic_mac": PEER,
        "seconds": 1,
        "order": "QI",
        "rate_hz": RATE,
        "center_hz": CENTER,
        "sample_count": TARGET,
        "csi_elf": "a" * 64,
        "iq_elf": "b" * 64,
    }

    def app(n):
        slot, other = ("iq", "csi") if n == 2 else ("csi", "iq")
        return {
            "mac": MAC,
            "boot": str(n) * 16,
            "state": "valid",
            "idle": True,
            "running": slot,
            "running_elf": plan[slot + "_elf"],
            "other_elf": plan[other + "_elf"],
            "last_op": str(n + 3) * 16 if n != 1 else None,
        }

    def transition(n):
        return {
            "status": "confirmed",
            "target": {
                "mac": MAC,
                "target": app(n)["running"],
                "boot": app(n - 1)["boot"],
                "csi_elf": plan["csi_elf"],
                "iq_elf": plan["iq_elf"],
                "bridge": False,
                "alternative_path": False,
            },
            "op": app(n)["last_op"],
            "original": app(n - 1),
            "observed": app(n),
            "error": None,
            "cleanup_error": None,
            "commit_ack": True,
            "confirmation_ack": True,
        }

    directory.mkdir()
    rec = {
        "before": app(1),
        "plan": plan,
        "sync": "unknown",
        "success": False,
        "order_verified": False,
        "silence_verified": False,
        "restored": False,
    }
    write(directory / "reservation.json", rec)
    rec["switch"] = transition(2)
    count = len(packets)
    host = {"host_overflows": 0, "foreign_packets": 0}
    if not legacy:
        host.update(
            schema="esr2-host/1",
            receive_wait="python_timeout",
            requested_buffer_bytes=1024,
            socket_buffer_bytes=2048,
            batch_packets=64,
            queue_capacity_packets=128,
            received_packets=count,
            enqueued_packets=count,
            processed_packets=count,
            overflow_packets=0,
            aborted_packets=0,
            unprocessed_packets=0,
            batches=int(count > 0),
            queue_peak_packets=count,
            peak_queue_wait_us=0,
            peak_batch_process_us=0,
            max_receive_gap_us=0,
            receive_span_us=100 if count else None,
            processing_span_us=105 if count else None,
        )
    evidence = {
        "protocol": "S31-ESR2-UART/1",
        "seconds": 1,
        "target": TARGET,
        "host": host,
        "device": app(2),
        "stop_confirmed": bool(end),
        "faults": {},
    }
    if end:
        evidence["terminal"] = {
            "status": end,
            "sent": PACKETS if end == "OK" else 3,
            "produced": TARGET if end == "OK" else 4 * PAIRS,
            "elapsed_us": 999999,
            "backlog": 1,
        }
        if end != "OK":
            evidence["faults"]["device"] = "板端停止 · " + end
    else:
        evidence["faults"]["control"] = "private / serial port"
    spool = _BoundedStream(directory / "stream", 7, max_bytes=2 * TARGET, order="QI")
    for packet in packets:
        first = PAIRS * packet
        spool.feed(
            HEADER.pack(b"ESR2", 2, 8, 7, RATE, first, 100 + first // 20)
            + bytes(PAYLOAD)
        )
    status = spool.finish(
        evidence=evidence,
        expected_end=TARGET if end == "OK" else None,
        error=" / ".join(evidence["faults"].values()),
    )
    if end:
        rec["stream"] = {
            **{k: status[k] for k in ("complete", "sha256", "gaps", "end_known")},
            "terminal": evidence["terminal"],
        }
        write(directory / "before-recovery.json", rec)
        rec["recovery"] = transition(3)
        if isolated:
            rec["recovery"].update(
                status="isolated",
                observed=app(2),
                error="MODE_TIMEOUT",
                confirmation_ack=False,
            )
            rec["error"] = "MODE_TIMEOUT"
        else:
            rec.update(restored=True, after=app(3), success=status["complete"])
    else:
        rec["error"] = "private error"
    write(directory / "result.json", rec)
    return directory


def with_diagnostics(directory, *, requested=False):
    path = directory / "stream" / "status.json"
    status = json.loads(path.read_bytes())
    ev = status["evidence"]
    ev["stop_requested"] = requested
    if requested:
        ev["faults"]["stop"] = status["error"] = "private stop request"
    host, confirmed = ev["host"], ev["stop_confirmed"]
    count = host["received_packets"]
    host.update(
        start_to_first_us=121 if count else None,
        received_at_end=max(0, count - 1) if confirmed else None,
        received_after_end=min(1, count) if confirmed else None,
        drain_idle_us=50001 if confirmed else None,
        drain_complete=True if confirmed else None,
        reorder_pending_before_finish=count - int(status["start_known"]),
        reorder_abandoned_packets=0,
    )
    write(path, status)
    return path, status


def nic():
    return {
        "run_epoch": 7,
        "same_adapter": True,
        "before": [100, 2, 1],
        "after": [120, 5, 1],
    }


def test_gap_distribution_includes_ranges_after_detail_cap(tmp_path):
    # 32 internal gaps of 4 packets, then a different gap before the final packet.
    packets = (*range(0, 161, 5), PACKETS - 1)
    row = report.summarize(fixture(tmp_path / "many", packets=packets))
    timeline = row["timeline"]
    assert len(timeline["gap_details"]) == 24 and timeline["gaps"] == 33
    assert timeline["first_gap_us"] == PAIRS / 20
    assert timeline["last_gap_end_us"] == (PACKETS - 1) * PAIRS / 20
    assert timeline["common_gap_sizes"] == [
        {"packets": 4, "occurrences": 32},
        {"packets": PACKETS - 162, "occurrences": 1},
    ]
    assert timeline["gap_start_mod3_counts"] == [11, 11, 11]
    assert timeline["common_gap_start_intervals"] == [{"packets": 5, "occurrences": 32}]


def test_gap_start_distances_cover_all_lines_and_keep_five_most_common(tmp_path):
    packets = [0]
    steps = [(3, 8), (5, 7), (7, 6), (9, 5), (11, 4), (13, 3), (15, 2)]
    for delta, count in steps:
        for _ in range(count):
            packets.append(packets[-1] + delta)
    # Each stored singleton introduces a gap starting one packet later.
    # The final long gap contributes its start, but no additional interval.
    packets.append(PACKETS - 1)
    timeline = report.summarize(fixture(tmp_path / "unequal", packets))["timeline"]
    assert timeline["gaps"] == 36 and timeline["omitted_gaps"] == 12
    assert timeline["gap_start_mod3_counts"] == [12, 15, 9]
    assert timeline["common_gap_start_intervals"] == [
        {"packets": step, "occurrences": count} for step, count in steps[:5]
    ]
    assert timeline["common_gap_sizes"][0] == {"packets": 2, "occurrences": 8}


def test_mixed_versions_are_compared_not_attributed(tmp_path, capsys):
    old = fixture(tmp_path / "old", legacy=True, isolated=True)
    new = fixture(tmp_path / "new")
    write(new / "nic.json", nic())
    assert (
        report.main(["--trial", "old=" + str(old), "--trial", "new=" + str(new)]) == 0
    )
    output = capsys.readouterr().out
    assert not any(
        x in output for x in (MAC, PEER, "1111111111111111", str(tmp_path), "private")
    )
    rows = json.loads(output)["trials"]
    previous, current = rows["old"], rows["new"]
    for row in (previous, current):
        assert row["stop_requested"] is None
        assert row["host"]["drain_complete"] is None
        assert row["host"]["reorder_abandoned_packets"] is None
    assert previous["recovery"] == "isolated" and previous["nic"] is None
    assert previous["packet_counts"]["submitted_minus_received"] is None
    assert current["recovery"] == "confirmed" and current["stop_confirmed"]
    assert current["board"]["status"] == "OK"
    assert current["packet_counts"] == {
        "target": PACKETS,
        "stored": 4,
        "submitted_minus_received": PACKETS - 4,
        "not_produced": 0,
        "produced_not_submitted": 0,
        "submitted_minus_stored": PACKETS - 4,
    }
    assert current["host"]["schema"] == "esr2-host/1"
    assert current["nic"]["unicast_minus_received"] == 16
    assert current["nic"]["discarded"] == 3
    time = current["timeline"]
    assert not time["complete"] and time["tail_received"] and time["end_known"]
    assert time["recorded_us"] == 134.4 and time["leading_gap_us"] == 33.6
    assert time["longest_contiguous_us"] == 67.2
    assert time["gap_details"][1] == {
        "position": "internal",
        "first_pair": 3 * PAIRS,
        "end_pair": 4 * PAIRS,
        "packets": 1,
        "first_us": 100.8,
        "duration_us": 33.6,
    }


@pytest.mark.parametrize("status", ["TX_DROP", "DMA_OVERRUN", "CANCELLED"])
def test_device_failure_does_not_fill_unknown_tail(tmp_path, status):
    result = report.summarize(fixture(tmp_path / "test", (0, 2), end=status))
    assert result["board"]["status"] == status
    assert result["packet_counts"]["not_produced"] == PACKETS - 4
    assert result["packet_counts"]["produced_not_submitted"] == 1
    assert result["packet_counts"]["submitted_minus_stored"] == 1
    assert result["timeline"]["missing_pairs"] == PAIRS
    assert result["timeline"]["gap_start_mod3_counts"] == [0, 1, 0]
    assert result["timeline"]["common_gap_start_intervals"] == []
    assert result["timeline"]["trailing_gap_us"] is None
    assert result["timeline"]["tail_received"] is None
    assert result["stop_confirmed"] and not result["timeline"]["end_known"]


@pytest.mark.parametrize("requested", [True, False])
@pytest.mark.parametrize("confirmed", [True, False])
def test_request_and_end_are_independent(tmp_path, requested, confirmed):
    terminal = ("CANCELLED" if requested else "OK") if confirmed else None
    trial = fixture(tmp_path / "test", (0, 2), end=terminal)
    with_diagnostics(trial, requested=requested)
    row = report.summarize(trial)
    assert row["stop_requested"] is requested
    assert row["stop_confirmed"] is confirmed
    h = row["host"]
    assert h["start_to_first_us"] == 121
    assert h["received_at_end"] == (1 if confirmed else None)
    assert h["received_after_end"] == (1 if confirmed else None)
    assert h["drain_complete"] is (True if confirmed else None)
    assert h["drain_idle_us"] == (50001 if confirmed else None)
    assert h["reorder_pending_before_finish"] == 1
    assert h["reorder_abandoned_packets"] == 0
    assert not row["timeline"]["complete"]
    assert "private" not in json.dumps(row)


def test_pipe_failure_preserves_independent_end_and_pending_counts(tmp_path):
    trial = fixture(tmp_path / "test", (0, 1, 2, 3))
    path, doc = with_diagnostics(trial)
    ev = doc["evidence"]
    ev["faults"]["archive"] = doc["error"] = "private writer failure"
    ev["host"].update(
        received_packets=6,
        enqueued_packets=6,
        processed_packets=5,
        unprocessed_packets=1,
        received_at_end=5,
        reorder_pending_before_finish=1,
        reorder_abandoned_packets=1,
        drain_complete=False,
    )
    write(path, doc)
    row = report.summarize(trial)
    assert row["stop_confirmed"] and not row["host"]["drain_complete"]
    assert row["host"]["reorder_abandoned_packets"] == 1
    assert row["packet_counts"]["stored"] == 4
    assert "private" not in json.dumps(row)
    ev["host"]["reorder_abandoned_packets"] = 0
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)
    ev["host"].update(
        reorder_pending_before_finish=3,
        reorder_abandoned_packets=3,
        enqueued_packets=12,
        unprocessed_packets=7,
        received_packets=12,
        received_at_end=11,
    )
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


def test_drain_timeout_with_no_received_packets(tmp_path):
    trial = fixture(tmp_path / "test", ())
    path, doc = with_diagnostics(trial)
    ev = doc["evidence"]
    ev["faults"]["drain"] = doc["error"] = "timeout"
    ev["host"].update(drain_complete=False, drain_idle_us=None)
    write(path, doc)
    h = report.summarize(trial)["host"]
    assert h["start_to_first_us"] is None and h["received_after_end"] == 0
    assert not h["drain_complete"] and h["drain_idle_us"] is None
    ev["host"]["start_to_first_us"] = 10
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


@pytest.mark.parametrize(
    "change",
    [
        {"start_to_first_us": -1},
        {"start_to_first_us": True},
        {"received_after_end": 2},
        {"received_at_end": None},
        {"received_after_end": True},
        {"drain_complete": False},
        {"drain_complete": 1},
        {"drain_idle_us": None},
        {"drain_idle_us": 2**64},
        {"reorder_pending_before_finish": 5},
        {"reorder_pending_before_finish": None},
        {"reorder_abandoned_packets": 1},
        {"reorder_abandoned_packets": False},
    ],
)
def test_inconsistent_worker_diagnostics_rejected(tmp_path, change):
    trial = fixture(tmp_path / "test")
    path, doc = with_diagnostics(trial)
    doc["evidence"]["host"].update(change)
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


def test_no_partial_snapshot_or_unconfirmed_end_counts(tmp_path):
    trial = fixture(tmp_path / "test", end=None)
    path, doc = with_diagnostics(trial, requested=True)
    ev = doc["evidence"]
    for bad in (0, False, None):
        ev["stop_requested"] = bad
        write(path, doc)
        with pytest.raises(ValueError):
            report.summarize(trial)
    ev["stop_requested"] = True
    ev["host"]["received_at_end"] = 0
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)
    del ev["host"]["received_at_end"]
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


def test_unknown_end_and_empty_window_are_distinct(tmp_path):
    missing = report.summarize(fixture(tmp_path / "lost", (0,), end=None))
    assert not missing["stop_confirmed"] and missing["board"] is None
    assert missing["recovery"] == "not_attempted"
    assert missing["packet_counts"]["submitted_minus_stored"] is None
    assert missing["timeline"]["missing_pairs"] == 0
    assert missing["timeline"]["gap_start_mod3_counts"] == [0, 0, 0]
    assert missing["timeline"]["common_gap_start_intervals"] == []
    assert "private" not in json.dumps(missing)
    empty = report.summarize(fixture(tmp_path / "empty", ()))
    assert empty["timeline"]["gap_details"][0]["position"] == "whole"
    assert empty["timeline"]["missing_pairs"] == TARGET
    assert empty["timeline"]["last_received_end"] is None


def test_bounded_details_retain_full_tail_and_count(tmp_path):
    row = report.summarize(fixture(tmp_path / "many", range(0, 60, 2)))
    t = row["timeline"]
    assert t["gaps"] == 30 and t["omitted_gaps"] == 6 and len(t["gap_details"]) == 24
    assert t["largest_gap_us"] == t["trailing_gap_us"] == (TARGET - 59 * PAIRS) / 20


@pytest.mark.parametrize(
    "updates",
    [
        {"run_epoch": 8},
        {"run_epoch": 7.0},
        {"same_adapter": False},
        {"same_adapter": 1},
        {"before": [1, 2]},
        {"after": [0, 0, 0]},
        {"before": [100, True, 1]},
        {"after": [2**64, 5, 1]},
    ],
)
def test_nic_is_optional_but_cannot_be_reassigned(tmp_path, updates):
    directory = fixture(tmp_path / "bench")
    write(directory / "nic.json", {**nic(), **updates})
    with pytest.raises(ValueError):
        report.summarize(directory)


def test_invalid_nic_interval_is_never_a_zero_or_valid_delta(tmp_path):
    directory = fixture(tmp_path / "bench")
    path = directory / "nic-unavailable.json"
    record = {"run_epoch": 7, "reason": "counter_decreased"}
    write(path, record)
    row = report.summarize(directory)
    assert row["nic"] is None and row["nic_unavailable"] == "counter_decreased"
    for change in ({"reason": "private"}, {"run_epoch": 8}, {"run_epoch": 7.0}):
        write(path, {**record, **change})
        with pytest.raises(ValueError):
            report.summarize(directory)
    write(path, record)
    write(directory / "nic.json", nic())
    with pytest.raises(ValueError):
        report.summarize(directory)


@pytest.mark.parametrize(
    ("name", "key", "new"),
    [
        ("reservation.json", "plan.seconds", 2),
        ("result.json", "after.boot", "1" * 16),
        ("result.json", "success", True),
        ("before-recovery.json", "stream.terminal.sent", 1),
        ("result.json", "recovery.target.boot", "3" * 16),
        ("stream/status.json", "evidence.device.boot", "1" * 16),
        ("stream/status.json", "evidence.simulated", True),
        ("stream/status.json", "evidence.terminal.elapsed_us", 1),
        ("stream/status.json", "evidence.host.processed_packets", 3),
        ("stream/status.json", "evidence.terminal.status", "UNKNOWN"),
        ("stream/status.json", "evidence.stop_confirmed", False),
        ("stream/status.json", "order", "IQ"),
        ("stream/status.json", "missing_pairs", 0),
    ],
)
def test_reject_inconsistent_receipts(tmp_path, name, key, new):
    directory = fixture(tmp_path / "bench")
    path = directory / name
    doc = json.loads(path.read_bytes())
    item = doc
    *fields, final = key.split(".")
    for field in fields:
        item = item[field]
    item[final] = new
    write(path, doc)
    with pytest.raises(ValueError):
        report.summarize(directory)


def test_tampered_bytes_or_offsets_do_not_produce_a_comparison(tmp_path, capsys):
    directory = fixture(tmp_path / "private_trial")
    stream = directory / "stream"
    index = stream / "index.jsonl"
    original = index.read_bytes()
    index.write_bytes(original.replace(b'"byte_offset":0', b'"byte_offset":2', 1))
    with pytest.raises(ValueError):
        report.summarize(directory)
    index.write_bytes(original)
    with (stream / "samples.iq8").open("r+b") as f:
        f.write(b"\xff")
    with pytest.raises(SystemExit):
        report.main(["--trial", "example=" + str(directory)])
    log = capsys.readouterr()
    assert not log.out and "private_trial" not in log.err


def test_driver_overflow_is_measured_separately_from_unreceived_packets(tmp_path):
    trial = fixture(tmp_path / "backlog")
    path = trial / "stream" / "status.json"
    status = json.loads(path.read_bytes())
    ev = status["evidence"]
    ev["host"].update(received_packets=6, host_overflows=1, overflow_packets=2)
    ev["faults"]["udp"] = status["error"] = "private socket error"
    write(path, status)
    row = report.summarize(trial)
    assert row["host"]["overflow_packets"] == 2
    assert row["packet_counts"]["submitted_minus_stored"] == PACKETS - 4
    assert row["packet_counts"]["submitted_minus_received"] == PACKETS - 6
    assert row["fault_stages"] == ["udp"]
    assert "private" not in json.dumps(row)


def test_failed_csi_recovery_is_not_evidence_of_an_incomplete_end(tmp_path):
    trial = fixture(tmp_path / "test", isolated=True)
    row = report.summarize(trial)
    assert row["stop_confirmed"] and row["timeline"]["end_known"]
    path = trial / "result.json"
    result = json.loads(path.read_bytes())
    result["restored"] = True
    write(path, result)
    with pytest.raises(ValueError):
        report.summarize(trial)


def blocked(trial, failure):
    """Run the real restore preflight over a one-reply memory transport."""
    path = trial / "result.json"
    record = json.loads(path.read_bytes())

    class Probe:
        def exchange(self, mac, request, timeout_s):
            assert mac == MAC and request == b"MINFO\n" and timeout_s > 0
            if failure == "MODE_PATH_LOST":
                raise OSError("private port")
            if failure == "MODE_UNSUPPORTED":
                return b"unsupported\n"
            if failure == "MODE_PROTOCOL":
                return b"truncated"
            device = PEER if failure == "MODE_WRONG_BOARD" else MAC
            boot = "4" * 16 if failure == "MODE_BOOT_CHANGED" else "2" * 16
            idle = 0 if failure == "MODE_NOT_READY" else 1
            other = "-" if failure == "MODE_IMAGE_MISMATCH" else "a" * 64
            return (
                f"@MODE 1 {device} {boot} iq {'b' * 64} {other} valid {idle} {'5' * 16}\n"
            ).encode()

    switch = record["switch"]
    transaction = ModeTransaction(
        Probe(), generation=1, authorized=lambda: failure != "NOT_AUTHORIZED"
    )
    transaction.results[MAC] = ModeResult(
        ModeTarget(**switch["target"]),
        switch["op"],
        status="confirmed",
        original=ModeInfo(**switch["original"]),
        observed=ModeInfo(**switch["observed"]),
    )
    step = transaction.restore()[MAC]
    assert step.status == "blocked" and step.error == failure
    record.pop("after")
    record.update(recovery=asdict(step), success=False, restored=False, error=failure)
    write(path, record)
    return record


@pytest.mark.parametrize(
    "failure",
    [
        "MODE_PATH_LOST",
        "MODE_PROTOCOL",
        "MODE_UNSUPPORTED",
        "NOT_AUTHORIZED",
        "MODE_WRONG_BOARD",
        "MODE_BOOT_CHANGED",
        "MODE_NOT_READY",
        "MODE_IMAGE_MISMATCH",
    ],
)
def test_blocked_restore_keeps_received_data_and_cannot_confirm(tmp_path, failure):
    trial = fixture(tmp_path / "blocked")
    result = blocked(trial, failure)
    normal = fixture(tmp_path / "normal")
    rows = report.report([("failed", trial), ("normal", normal)])["trials"]
    assert rows["failed"]["recovery"] == "blocked"
    assert rows["normal"]["recovery"] == "confirmed"
    assert rows["failed"]["timeline"] == rows["normal"]["timeline"]
    assert rows["failed"]["stop_confirmed"] and rows["failed"]["timeline"]["end_known"]
    out = json.dumps(rows)
    assert all(
        x not in out
        for x in (
            MAC,
            PEER,
            "4" * 16,
            result["recovery"]["op"],
            str(tmp_path),
            "private",
        )
    )


@pytest.mark.parametrize(
    ("key", "fake"),
    [
        ("commit_ack", True),
        ("confirmation_ack", 0),
        ("cleanup_error", "MODE_TIMEOUT"),
        ("op", "5" * 16),
        ("original", {}),
        ("observed", {}),
        ("status", "confirmed"),
        ("error", "MODE_BOOT_CHANGED"),
        ("error", "private message"),
        ("target.boot", "1" * 16),
        ("target.mac", PEER),
        ("target.bridge", True),
        ("target.iq_elf", "a" * 64),
        ("result.after", {}),
        ("result.success", True),
        ("result.restored", True),
        ("result.error", "MODE_TIMEOUT"),
    ],
)
def test_blocked_without_probe_rejects_fabricated_recovery(tmp_path, key, fake):
    trial = fixture(tmp_path / "blocked")
    doc = blocked(trial, "MODE_PATH_LOST")
    step = doc["recovery"]
    if key.startswith("target."):
        step["target"][key.split(".")[1]] = fake
    elif key.startswith("result."):
        doc[key.split(".")[1]] = fake
    else:
        step[key] = fake
        if key == "error":
            doc["error"] = fake
    write(trial / "result.json", doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mac", PEER),
        ("boot", "2" * 16),
        ("idle", 1),
        ("state", "other"),
        ("running_elf", "bad"),
        ("observed_only", "7" * 16),
        ("error", "MODE_NOT_READY"),
    ],
)
def test_blocked_with_probe_requires_same_identity_and_exact_reason(
    tmp_path, field, value
):
    trial = fixture(tmp_path / "blocked")
    doc = blocked(trial, "MODE_BOOT_CHANGED")
    step = doc["recovery"]
    if field == "error":
        doc["error"] = step["error"] = value
    elif field == "observed_only":
        step["observed"]["boot"] = value
    else:
        step["original"][field] = step["observed"][field] = value
    write(trial / "result.json", doc)
    with pytest.raises(ValueError):
        report.summarize(trial)


def test_no_capture_is_not_a_whole_missing_window(tmp_path):
    example = fixture(tmp_path / "source")
    trial = tmp_path / "declined"
    trial.mkdir()
    for name in ("reservation.json", "before-recovery.json", "result.json"):
        doc = json.loads((example / name).read_bytes())
        if "stream" in doc:
            doc["stream"] = {
                "started": False,
                "complete": False,
                "error": "private link",
            }
        write(trial / name, doc)
    row = report.summarize(trial)
    assert row["stage"] == "not_started" and row["recovery"] == "confirmed"
    assert "timeline" not in row and "private" not in json.dumps(row)
