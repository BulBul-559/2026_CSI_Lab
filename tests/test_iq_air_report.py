"""Check iq_anchor bridge evidence with synthetic UARTs and no network access."""

import json
from dataclasses import asdict

import pytest
from test_iq_air_read import _session
from test_iq_air_window_host import Windows

from csi_lab.hardware.iq_mode import ModeInfo, ModeResult, ModeTarget
from tools.acceptance import iq_air_report as audit
from tools.acceptance.iq_anchor import PRIORITY_TAIL, fingerprint


def _write(path, obj):
    path.write_bytes(json.dumps(obj).encode())


def _swap(previous, boot, op):
    new = "iq" if previous.running == "csi" else "csi"
    observed = ModeInfo(
        previous.mac,
        boot,
        new,
        previous.other_elf,
        previous.running_elf,
        "valid",
        True,
        op,
    )
    images = {previous.running: previous.running_elf, new: previous.other_elf}
    target = ModeTarget(previous.mac, previous.boot, new, images["csi"], images["iq"])
    return ModeResult(
        target,
        op,
        "confirmed",
        previous,
        observed,
        commit_ack=True,
        confirmation_ack=True,
    )


def _trial(folder, *, full=True, fault="", tx_failure=False):
    # Reuse actual coordinator persistence, release and selective-repair logic
    # against byte-oriented doubles. Add synthetic preflight and TX timings.
    rx, _, report, finish = _session(
        folder, fault=None if full else fault, window=Windows(fault) if full else None
    )
    plan, r = report["plan"], report["round"]
    tx = plan["tx"]
    plan.update(
        trace_tail=list(PRIORITY_TAIL),
        first_anomaly=True,
        rate_hz=20_000_000,
        delay_us=50000,
        schedule_us=[1000, 2000, 3500, 0, 7000],
        center_hz=2462000000,
        rx_lead_us=100,
        tx_latency=True,
    )
    sender = ModeInfo(tx, "9" * 16, "csi", "3" * 64, "4" * 64, "valid", True, None)
    original = ModeInfo(
        rx.mac,
        "5" * 16,
        "csi",
        rx.initial.other_elf,
        rx.initial.running_elf,
        "valid",
        True,
        None,
    )
    swap = _swap(original, rx.boot, "6" * 16)
    report["air_probe"].update(group="7" * 32)
    reservation = {
        "run_id": report["run_id"],
        "plan": plan,
        "restored": False,
        "before": {tx: asdict(sender), rx.mac: asdict(original)},
        "air_probe": report["air_probe"],
        "guard_epoch_sha256": "8" * 64,
    }
    _write(folder / "reservation.json", reservation)
    report.update(reservation, switch={rx.mac: asdict(swap)})
    r.update(
        plan_hash=fingerprint(plan),
        token_sha256="e" * 64,
        same_event_verified=False,
        aligned=False,
        tx_status="@ISTAT 1 done 5 5 5 - home",
        times=[],
        tx_latency=[],
    )
    r["members"][tx] = sender.boot
    r["receivers"][rx.mac].update(
        rx_ctrl_us=12,
        callback_us=100000,
        proxy_us=149907,
        proxy_delay_us=49907,
        proxy_calibrated=False,
    )
    for i, (kind, t) in enumerate(
        zip("RADVB", [0, 51000, 52000, 53500, 57000], strict=True)
    ):
        r["times"].append(
            {
                "kind": kind,
                "slot": int(kind == "D"),
                "seq": i,
                "scheduled_us": t,
                "submitted_us": t,
                "callback_us": t + 180,
            }
        )
        r["tx_latency"].append(f"@ILAT 1 {i} {t + 1} {t + 10} {t + 180}")
    if tx_failure:
        r.update(
            times=[],
            trigger_verified=False,
            error="private error",
            tx_status="@ISTAT 1 failed 1 0 5 TIMEOUT home",
            failed_times=["@ITIME 1 0 R 0 0 0 0 -1 -1"],
            tx_latency=["@ILAT 1 0 1 10 -1"]
            + [f"@ILAT 1 {i} -1 -1 -1" for i in range(1, 5)],
        )
    finish()
    if not report.get("recovery_deferred"):
        back = _swap(swap.observed, "f" * 16, "2" * 16)
        report.update(
            restored=True,
            recovery={rx.mac: asdict(back)},
            after={tx: asdict(sender), rx.mac: asdict(back.observed)},
        )
    _write(folder / "result.json", report)
    return rx.mac


def _mutate(folder, transform, files=("result.json", "before-release.json")):
    for name in files:
        path = folder / name
        state = json.loads(path.read_bytes())
        transform(state)
        _write(path, state)


def test_three_fragments_never_imply_full_copy_or_sample_sync(tmp_path, capsys):
    leaf = _trial(tmp_path, full=False)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert audit.main([str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert leaf not in text and str(tmp_path) not in text and "7" * 32 not in text
    (row,) = json.loads(text)["results"]
    assert (
        row["verdict"] == "sample_only" and row["passed"] and not row["full_transfer"]
    )
    assert row["transfer"] == {"sampled_blocks": 3, "sampled_bytes": 112}
    assert row["released"] and row["restored"] and row["trigger_verified"]
    assert not row["same_event_verified"] and not row["sample_sync_verified"]
    assert audit.main([str(tmp_path), "--require-full"]) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    "fault,extra,repairs,damaged",
    [("", 0, 0, 0), ("last", 1, 1, 0), ("repair", 1, 3, 1), ("loss", 6, 32, 0)],
)
def test_full_directory_replays_real_mask_order_and_uneven_last_window(
    tmp_path, fault, extra, repairs, damaged
):
    _trial(tmp_path, fault=fault)
    row = audit.inspect(tmp_path, require_full=True)
    assert (
        row["passed"] and row["full_transfer"] and row["verdict"] == "window_verified"
    )
    assert row["timing"]["latency"] == "bound" and row["rx_proxy_delay_us"] == 49907
    t = row["transfer"]
    assert t["extra_requests"] == extra and t["requests"] == 141 + extra
    assert t["repair_blocks"] == repairs and t["damaged_blocks"] == damaged
    assert t["missing_responses"] == repairs - damaged
    assert t["total_blocks"] == 2244 and t["confirmed_bytes"] == 358912


def test_host_timing_and_crc_observations_are_optional_for_older_runs(tmp_path):
    _trial(tmp_path, fault="repair")
    transfer = audit.inspect(tmp_path)["transfer"]
    assert transfer["first_crc_error_indices"] == [4]
    assert transfer["host_timing_us"]["body_read"] > 0
    _mutate(tmp_path, lambda r: r["air_result"]["crc_errors"][0].update(index=3))
    assert audit.inspect(tmp_path)["error"] == "AIR_TRANSFER"
    _mutate(tmp_path, lambda r: r["air_result"].pop("crc_errors"))
    assert not audit.inspect(tmp_path)["passed"]
    _mutate(tmp_path, lambda r: r["air_result"].pop("host_timing_us"))
    assert audit.inspect(tmp_path)["passed"]


@pytest.mark.parametrize("fault", ["exhaust", "noend", "conflict", "stale", "short"])
def test_recorded_radio_failures_are_never_upgraded(tmp_path, fault):
    _trial(tmp_path, fault=fault)
    row = audit.inspect(tmp_path)
    assert (
        row["error"] == "AIR_TRANSFER"
        and row["reported_error"] == "AIR_CHECK_UNCONFIRMED"
    )
    assert row["wired_verified"] and row["recovery_deferred"] and not row["released"]
    assert not row["passed"] and not row["full_transfer"]
    assert row["air_failure"] == {
        "stage": "verify" if fault == "conflict" else "windows",
        "closed": True,
    }


@pytest.mark.parametrize(
    "fault,stage,closed",
    [("IHLINK", "open", True), ("IHOFF", "close", False), ("tail", "samples", True)],
)
def test_lost_acknowledgement_keeps_ownership_and_preserves_failure_stage(
    tmp_path, fault, stage, closed
):
    _trial(tmp_path, full=False, fault=fault)
    row = audit.inspect(tmp_path)
    assert row["air_failure"] == {"stage": stage, "closed": closed}
    assert row["recovery_deferred"] and not row["passed"]
    _mutate(tmp_path, lambda r: r.update(restored=True), ["result.json"])
    assert audit.inspect(tmp_path)["error"] == "AIR_FAILURE_EVIDENCE"


def test_lost_release_acknowledgement_has_no_proof_of_release_or_restoration(tmp_path):
    _trial(tmp_path, full=False)
    held = json.loads((tmp_path / "before-release.json").read_bytes())
    held.update(error="RELEASE_UNCONFIRMED")
    _write(tmp_path / "result.json", held)
    row = audit.inspect(tmp_path)
    assert row["error"] == "RELEASE" and row["closed"] and not row["released"]
    assert row["recovery_deferred"] and not row["restored"]
    next(iter(held["retention"].values()))["released"] = True
    _write(tmp_path / "result.json", held)
    assert audit.inspect(tmp_path)["error"] == "RELEASE_FAILURE_EVIDENCE"


def test_failed_transmission_can_return_to_csi_without_passing_wireless(tmp_path):
    _trial(tmp_path, tx_failure=True)
    row = audit.inspect(tmp_path)
    assert row["error"] == "TX_FAILED" and row["released"] and row["restored"]
    assert row["tx_failure"] == {"stage": "R", "reason": "TIMEOUT", "evidence": "bound"}
    assert not row["trigger_verified"] and not row["passed"]
    assert "private" not in json.dumps(row)


@pytest.mark.parametrize(
    "name",
    [
        "wireless.iq8",
        "original",
        "before-release.json",
        "reservation.json",
        "result.json",
    ],
)
def test_missing_or_corrupt_artifact(tmp_path, name):
    leaf = _trial(tmp_path)
    path = tmp_path / (leaf + ".iq8" if name == "original" else name)
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert not audit.inspect(tmp_path)["passed"]
    path.unlink()
    assert not audit.inspect(tmp_path)["passed"]


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda a: a.update(segment_tag="a" * 32),
        lambda a: a.update(verified=1),
        lambda a: a.update(closed=False),
        lambda a: a.update(file="../private"),
        lambda a: a.update(duration_ms=30000),
        lambda a: a.update(duration_ms=a["link_elapsed_ms"] + 1),
        lambda a: a.update(link_elapsed_ms=30000),
        lambda a: a.update(stage="verify"),
        lambda a: a.update(duration_ms=float("nan")),
        lambda a: a.update(confirmed_bytes=358911),
        lambda a: a.update(damaged_blocks=0),
        lambda a: a.update(extra_requests=0),
        lambda a: a.update(repair_blocks=1),
        lambda a: a["windows"][0].update(state="OK"),
        lambda a: a["windows"][0].update(first=False),
        lambda a: a["windows"][0].update(valid=65535),
        lambda a: a["windows"][1].update(asked=1, received=1, valid=1),
        lambda a: a["windows"][1].update(asked=0xFFFF, received=0xFFFF, valid=0xFFFF),
        lambda a: a["windows"][-1].update(asked=31, received=31, valid=31),
        lambda a: a["windows"][-1].update(state="NOEND"),
        lambda a: a["windows"].pop(1),
        lambda a: a["windows"].append(a["windows"][-1]),
    ],
)
def test_reject_forged_concordant_checkpoints(tmp_path, corrupt):
    _trial(tmp_path, fault="repair")
    _mutate(tmp_path, lambda state: corrupt(state["air_result"]))
    assert audit.inspect(tmp_path)["error"] == "AIR_TRANSFER"


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["air_result"]["blocks"][0].update(frame_sha256="f" * 64),
        lambda r: r["air_result"]["blocks"].reverse(),
        lambda r: r["air_result"].update(full_transfer=True),
        lambda r: r["round"].update(stop_unconfirmed=True),
        lambda r: r["round"].update(error="sensitive"),
        lambda r: r["round"].update(trigger_verified=False),
        lambda r: r["round"].update(tx_status="@ISTAT 2 done 5 5 5 - home"),
        lambda r: r["round"]["times"][1].update(slot=False),
        lambda r: r["round"]["times"][2].update(callback_us=52501),
        lambda r: r["round"]["tx_latency"].pop(),
        lambda r: next(iter(r["round"]["receivers"].values())).update(
            proxy_delay_us=49899
        ),
        lambda r: next(iter(r["round"]["receivers"].values())).update(signature=True),
        lambda r: next(iter(r["switch"].values()))["target"].update(bridge=True),
    ],
)
def test_three_block_timing_ownership_and_identity(tmp_path, change):
    _trial(tmp_path, full=False)
    _mutate(tmp_path, change)
    assert not audit.inspect(tmp_path)["passed"]


@pytest.mark.parametrize(
    "name,change",
    [
        ("reservation.json", lambda r: r["air_probe"].update(group="a" * 32)),
        ("reservation.json", lambda r: r.update(guard_epoch_sha256="a" * 64)),
        ("before-release.json", lambda r: r.update(recovery_deferred=False)),
        ("before-release.json", lambda r: r["air_result"].update(closed=False)),
        (
            "before-release.json",
            lambda r: next(iter(r["retention"].values())).update(released=True),
        ),
        (
            "result.json",
            lambda r: next(iter(r["retention"].values())).update(released=False),
        ),
        (
            "result.json",
            lambda r: next(iter(r["retention"].values()))["blocks"][0].update(
                crc32="11111111"
            ),
        ),
        ("result.json", lambda r: r.update(recovery_deferred=True)),
        ("result.json", lambda r: r.update(error="sensitive")),
        ("result.json", lambda r: r.update(restored=False)),
        (
            "result.json",
            lambda r: next(iter(r["recovery"].values())).update(error="sensitive"),
        ),
        (
            "result.json",
            lambda r: next(iter(r["after"].values())).update(boot="7" * 16),
        ),
    ],
)
def test_held_and_released_snapshots_must_match_the_same_reservation(
    tmp_path, name, change
):
    _trial(tmp_path, full=False)
    _mutate(tmp_path, change, [name])
    row = audit.inspect(tmp_path)
    assert not row["passed"] and "sensitive" not in json.dumps(row)


def test_no_private_fields_in_error_text_and_duplicate_keys_rejected(tmp_path, capsys):
    leaf = _trial(tmp_path, full=False)
    path = tmp_path / "result.json"
    path.write_bytes(b'{"private":0, "private":1,' + path.read_bytes()[1:])
    assert audit.main([str(tmp_path)]) == 1
    result = capsys.readouterr().out
    assert (
        "private" not in result and leaf not in result and str(tmp_path) not in result
    )
    assert json.loads(result)["results"][0]["error"] == "RESULT"
