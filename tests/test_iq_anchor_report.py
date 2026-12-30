"""Offline T10 evidence and denominator tests. No serial ports or external decoder."""

import json
import shutil
from copy import deepcopy

import pytest
from test_iq_events import TAG, fixture
from test_iq_he import _make

from tools.acceptance import iq_anchor_report as report
from tools.acceptance import iq_he


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def decoded(tmp_path):
    base, x, _ = _make(tmp_path)
    assert iq_he.verify(base, x)["relative_fit_supported"]
    x.rename(base / "decoder")
    return base


def test_recompute_and_redact_even_with_details(tmp_path, capsys):
    base = decoded(tmp_path)
    x = base / "decoder"
    (x / "audit.json").write_bytes(b"corrupt cached verdict")
    prior = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    assert report.main([str(tmp_path), str(base), "--details"]) == 0
    text = capsys.readouterr().out
    summary = json.loads(text)
    assert summary["attempts"] == summary["sent"] == summary["restored"] == 1
    assert summary["same_event_verified"] == summary["relative_fit_supported"] == 1
    assert not summary["sample_sync_verified"] and not summary["absolute_time_verified"]
    assert summary["duplicates"] == 0
    assert summary["errors_by_attempt"] == {}
    (group,) = summary["groups"]
    assert group["anchor_hits"] == group["complete_payloads"] == 2
    assert group["same_event_fraction_per_attempt"] == 1
    assert group["profile"]["anchor_pairs"] == 163840
    timing = group["timing"]
    assert timing["relative_offset_samples"]["median"] == 13
    assert timing["common_samples"]["min"] == 163840 - 13
    assert timing["validation_residual_samples"]["max"] == 0
    assert timing["rx0_proxy_delay_us"]["median"] == 50000
    assert timing["tx_D1_callback_us"]["p95"] == 200
    assert "tx_D2_callback_us" not in timing
    run = read(base / "result.json")
    for sensitive in (
        TAG.hex(),
        "mpdu_hex",
        "iq8",
        tmp_path.name,
        run["run_id"],
        run["round"]["token_sha256"],
        *run["before"],
    ):
        assert sensitive not in text
    assert prior == {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}


def test_recheck_each_exchange_artifact_and_raw_file(tmp_path):
    base = decoded(tmp_path)
    x = base / "decoder"
    for file, expected in [
        ("request", "REQUEST_CHANGED"),
        ("response", "DECODER_ROW_COUNT"),
        ("evidence", "EVIDENCE_CHANGED"),
    ]:
        path = x / (file + ".json")
        value = read(path)
        edited = deepcopy(value)
        if file == "response":
            edited["receivers"][0]["rows"].pop(0)  # Unclassified, still required.
        else:
            edited["run_id"] = "do-not-disclose"
        write(path, edited)
        result = report.summarize([tmp_path], details=True)
        assert result["trigger_verified"] == 1
        assert result["same_event_verified"] == 0
        assert result["errors_by_attempt"] == {expected: 1}
        assert "do-not-disclose" not in json.dumps(result)
        write(path, value)
    path = next(base.glob("*.iq8"))
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    result = report.summarize([base])
    assert result["anchor_hits"] == 2 and result["complete_payloads"] == 1
    assert not result["trigger_verified"] and not result["same_event_verified"]
    assert result["groups"][0]["timing"]["relative_offset_samples"]["missing"] == 1


def test_dedup_cross_root_and_conflicting_archives(tmp_path):
    base = decoded(tmp_path)
    copy = shutil.copytree(base, tmp_path / "clone")
    summary = report.summarize([base, copy, tmp_path])
    assert (
        summary["attempts"]
        == summary["duplicates"]
        == summary["same_event_verified"]
        == 1
    )
    path = copy / "decoder" / "response.json"
    path.write_bytes(b"{}")
    summary = report.summarize([tmp_path])
    assert summary["duplicates"] == summary["attempts"] == 1
    assert not summary["same_event_verified"]
    assert summary["errors_by_attempt"] == {"CONFLICTING_COPY": 1}
    assert summary["groups"][0]["timing"]["common_samples"]["n"] == 0


def test_failed_timing_and_failed_reservation_remain_in_denominator(tmp_path):
    base, _ = fixture(tmp_path)
    path = base / "result.json"
    record = read(path)
    record["round"].update(
        error="private notes", tx_status="@ISTAT 3 failed 2 2 6 TIMEOUT home"
    )
    write(path, record)
    reservation = read(base / "reservation.json")
    reservation["run_id"] = "1" * 32
    missing = tmp_path / "missing"
    missing.mkdir()
    write(missing / "reservation.json", reservation)
    summary = report.summarize([tmp_path], details=True)
    (group,) = summary["groups"]
    assert group["attempts"] == 2
    assert group["sent"] == group["both_payloads"] == 1
    assert group["anchor_fraction_per_sent_receiver"] == 1
    assert group["same_event_fraction_per_attempt"] == 0
    assert group["tx_timing_verified"] == group["trigger_verified"] == 0
    assert group["errors_by_attempt"] == {
        "MISSING_OR_INVALID_RESULT": 1,
        "TX_TIMEOUT": 1,
    }
    assert "private notes" not in json.dumps(summary)
    assert group["timing"]["tx_B_callback_us"]["missing"] == 2
    assert group["tx_failures"]["by_evidence"] == {"missing": 1}
    assert group["tx_failure_timing"]["A"]["callback_delta_us"]["missing"] == 1


def test_mixed_failure_relative_to_callback_origin_not_r_submission(tmp_path):
    base, _, _ = _make(tmp_path, models=("C5", "S31"), reference_callback_us=1875)
    path = base / "result.json"
    record = read(path)
    r = record["round"]
    n = r["round_no"]
    r.update(
        tx_status=f"@ISTAT {n} failed 4 4 5 TIMEOUT home",
        times=[],
        failed_times=[
            f"@ITIME {n} 0 R 0 0 0 0 1875 1",
            f"@ITIME {n} 1 A 0 1 52875 52880 53177 1",
            f"@ITIME {n} 2 D 1 2 53875 53879 54136 1",
            f"@ITIME {n} 3 V 0 3 55375 55379 56230 1",
        ],
    )
    write(path, record)
    before = path.read_bytes()
    result = report.summarize([base], details=True)
    assert path.read_bytes() == before
    assert result["both_payloads"] == result["restored"] == 1
    assert (
        result["tx_timing_verified"]
        == result["trigger_verified"]
        == result["same_event_verified"]
        == 0
    )
    failure = result["details"][0]["tx_failure"]
    assert failure["reason"] == "TIMEOUT" and failure["stage"] == "V"
    assert failure["evidence"] == "bound"
    assert failure["events"]["R"]["callback_delta_us"] == 1875
    assert failure["events"]["D1"]["callback_delta_us"] == 261
    assert failure["events"]["V"] == {
        "scheduled_us": 55375,
        "submitted_delta_us": 4,
        "submitted_limit_us": 200,
        "submitted_over_limit": False,
        "callback_status": "accepted",
        "callback_delta_us": 855,
        "callback_limit_us": 500,
        "callback_over_limit": True,
    }
    (group,) = result["groups"]
    assert group["timing"]["tx_V_callback_us"]["missing"] == 1
    assert list(group["tx_failure_timing"]) == ["V"]
    assert group["tx_failure_timing"]["V"]["callback_delta_us"]["limit_us"] == 500
    assert group["tx_failure_timing"]["V"]["callback_delta_us"]["over_limit"] == 1
    assert "@ITIME" not in json.dumps(result)
    r["failed_times"][3] = f"@ITIME {n} 3 V 0 3 53500 53504 54355 1"
    write(path, record)
    assert report.inspect(base)["tx_failure"]["evidence"] == "rejected"


def test_failed_stage_separates_callback_result_from_deadline(tmp_path):
    base, _ = fixture(tmp_path, one_slot=True)
    record = read(base / "result.json")
    r = record["round"]
    n = r["round_no"]
    for code, acked, cb, ok, status, delay, late in [
        ("TIMEOUT", 1, 5993, 1, "accepted", 5993, True),
        ("LATE_ACK", 1, 4001, 1, "accepted", 4001, True),
        ("NACK", 0, 4000, 0, "rejected", 4000, False),
        ("TIMEOUT", 0, -1, -1, "unknown", None, None),
    ]:
        r.update(
            tx_status=f"@ISTAT {n} failed 1 {acked} 5 {code} home",
            times=[],
            failed_times=[f"@ITIME {n} 0 R 0 0 0 0 {cb} {ok}"],
        )
        write(base / "result.json", record)
        result = report.summarize([base], details=True)
        assert result["tx_failures"]["by_stage"] == {"R": 1}
        event = result["details"][0]["tx_failure"]["events"]["R"]
        assert event["callback_status"] == status
        assert event["callback_delta_us"] == delay
        assert event["callback_limit_us"] == 4000
        assert event["callback_over_limit"] is late
        stats = result["groups"][0]["tx_failure_timing"]["R"]["callback_delta_us"]
        assert stats["missing"] == int(delay is None)
        assert stats["limit_us"] == 4000
        assert stats["over_limit"] == int(late is True)
        assert result["tx_timing_verified"] == result["same_event_verified"] == 0
    # SEND rejected A before it was queued. Do not attribute R's time to A.
    r.update(
        tx_status=f"@ISTAT {n} failed 1 1 5 SEND home",
        failed_times=[f"@ITIME {n} 0 R 0 0 0 0 4000 1"],
    )
    write(base / "result.json", record)
    group = report.summarize([base])["groups"][0]
    assert group["tx_failures"]["by_stage"] == {"A": 1}
    assert group["tx_failure_timing"]["A"]["submitted_delta_us"]["missing"] == 1


def test_invalid_failure_binding_never_discloses_diagnostics(tmp_path):
    base, _ = fixture(tmp_path, one_slot=True)
    path = base / "result.json"
    record = read(path)
    r = record["round"]
    n = r["round_no"]
    first = f"@ITIME {n} 0 R 0 0 0 0 200 1"
    second = f"@ITIME {n} 1 A 0 1 51000 51201 51600 1"
    valid = f"@ISTAT {n} failed 2 2 5 TIMEOUT home"
    r.update(tx_status=valid, times=[], failed_times=[first, second])
    write(path, record)
    assert report.inspect(base)["tx_failure"]["events"]["A"]["submitted_over_limit"]
    for status, lines in [
        (valid, [first]),
        (valid, [first, first]),
        (valid, [first, second, second]),
        (valid, [first, second + " private"]),
        (valid, [first, second.replace("A 0", "D 1")]),
        (valid, [first, second.replace("51600", "50999")]),
        (valid, [first, second.replace("51600 1", "-1 -1")]),
        (valid, [first, second.replace(f"@ITIME {n} ", f"@ITIME {n + 1} ")]),
        (valid.replace("2 2 5", "2 1 5"), [first, second]),
        (valid.replace("TIMEOUT", "NACK"), [first, second]),
        (valid.replace("2 2 5", "2 0 5"), [first, second]),
        (valid.replace("2 2 5", "2 2 6"), [first, second]),
        (valid.replace(f"@ISTAT {n} ", f"@ISTAT {n + 1} "), [first, second]),
        (valid.replace("TIMEOUT", "private"), [first, second]),
    ]:
        r.update(tx_status=status, failed_times=lines)
        write(path, record)
        result = report.summarize([base], details=True)
        assert result["tx_failures"]["by_evidence"] == {"rejected": 1}
        assert not result["details"][0]["tx_failure"]["events"]
        assert not result["tx_timing_verified"]
        assert all(
            word not in json.dumps(result) for word in ("private", "@ITIME", "@ISTAT")
        )


def test_failed_storage_does_not_mask_tx_timing_or_allow_decode(tmp_path):
    base, _ = fixture(tmp_path)
    path = base / "result.json"
    record = read(path)
    record["storage_confirmed"] = False
    write(path, record)
    result = report.summarize([base])
    assert result["tx_timing_verified"] == 1 and result["same_event_verified"] == 0
    assert result["errors_by_attempt"] == {"PAYLOAD_NOT_CONFIRMED": 1}
    with pytest.raises(ValueError, match="PAYLOAD_NOT_CONFIRMED"):
        iq_he._request(base)
    record.update(storage_confirmed=True, guard_epoch_sha256="a" * 64)
    write(path, record)
    with pytest.raises(ValueError, match="RESERVATION_CHANGED"):
        iq_he._request(base)


def test_failed_dma_still_counts_anchor_and_recovery_needs_proof(tmp_path):
    base, _ = fixture(tmp_path)
    path = base / "result.json"
    record = read(path)
    rx = record["plan"]["rx"][0]
    record["round"]["receivers"][rx].update(
        verified=False, receipt="IQ8CHAIN 179456 step 23 ready 0"
    )
    record["recovery"][rx]["observed"]["boot"] = "invalid"
    write(path, record)
    result = report.summarize([base])
    assert result["tx_timing_verified"] == 1
    assert result["anchor_hits"] == 2 and result["complete_payloads"] == 1
    assert result["rx_failed_steps"] == {"23": 1}
    assert result["restored"] == 0
    assert result["errors_by_attempt"] == {
        "RX_PAYLOAD_UNVERIFIED": 1,
        "RESTORE_UNVERIFIED": 1,
    }


def test_strict_profiles_and_missing_decode(tmp_path):
    base, _ = fixture(tmp_path)
    template = read(base / "reservation.json")
    tx = template["plan"]["tx"]
    for number in range(1, 8):
        new = deepcopy(template)
        new["run_id"] = f"{number:032x}"
        plan = new["plan"]
        if number == 1:
            plan["rx_lead_us"] = 500
        elif number == 2:
            plan["schedule_us"][3] = 0
        elif number == 3:
            plan["anchor_pairs"] = 163840
        elif number == 4:
            plan["rx"].reverse()
        elif number == 5:
            plan["tx"], plan["rx"][0] = plan["rx"][0], tx
        elif number == 6:
            new["before"][tx]["running_elf"] = "f" * 64
        else:
            new["before"][plan["rx"][1]]["other_elf"] = "f" * 64
        dest = tmp_path / str(number)
        dest.mkdir()
        write(dest / "reservation.json", new)
    summary = report.summarize([tmp_path])
    assert summary["attempts"] == len(summary["groups"]) == 8
    assert summary["errors_by_attempt"]["NO_INDEPENDENT_DECODE"] == 1
    assert summary["trigger_verified"] == 1 and not summary["same_event_verified"]
    assert all(g["attempts"] == 1 for g in summary["groups"])


def test_malformed_attempt_and_missing_root_redacted(tmp_path, capsys):
    (tmp_path / "result.json").write_bytes(b"{}")
    wired = tmp_path / "wired"
    wired.mkdir()
    write(
        wired / "reservation.json",
        {
            "plan": dict.fromkeys(
                ("mac", "model", "csi_elf", "iq_elf", "profile"), "wired"
            )
        },
    )
    assert report.main([str(tmp_path)]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert (
        summary["unassigned"] == summary["attempts"] == summary["excluded_wired"] == 1
    )
    with pytest.raises(SystemExit):
        report.main([str(tmp_path / "private")])
    assert "private" not in capsys.readouterr().err


def test_sent_and_reserved_denominators_with_rejected_run(tmp_path):
    base = decoded(tmp_path)
    failed = tmp_path / "rejected"
    failed.mkdir()
    initial = read(base / "reservation.json")
    outcome = read(base / "result.json")
    initial["run_id"] = outcome["run_id"] = outcome["round"]["run_id"] = "2" * 32
    outcome["round"].update(sent=False, times=[], error="not prepared")
    write(failed / "reservation.json", initial)
    write(failed / "result.json", outcome)
    (group,) = report.summarize([tmp_path])["groups"]
    assert group["attempts"] == 2 and group["sent"] == 1
    assert group["same_event_fraction_per_sent"] == 1
    assert group["same_event_fraction_per_attempt"] == 0.5
    assert group["timing"]["relative_offset_samples"]["missing"] == 1
    assert group["errors_by_attempt"] == {"NOT_STARTED": 1}
