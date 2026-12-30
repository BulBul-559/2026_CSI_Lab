"""Published station → synthetic burst → isolated Hub archive and research H5."""

import hashlib
import io
import zlib
from copy import deepcopy
from dataclasses import asdict, replace
from uuid import UUID

import pytest
from test_hub import headers
from test_hub import hub as hub_fixture
from test_iq_plans import publish
from test_iq_schedule import mixed, setup
from test_layouts import rejected
from test_plans import checked

from csi_lab.hardware.iq_anchor import DELAY_US, PAIRS, RATE, receiver_models
from csi_lab.hardware.iq_mode import ModeInfo, ModeResult, ModeTarget
from csi_lab.iq_capture_anchor import QUIET, fingerprint, quiet_plan
from csi_lab.signal import iq_h5, iq_replay
from csi_lab.signal.iq_events import LABELS
from csi_lab.signal.iq_receipt import verify_capture
from csi_lab.store import uid

hub = hub_fixture


def _change(prev, i):
    csi = prev["running"] == "csi"
    desired = "iq" if csi else "csi"
    first, second = prev["running_elf"], prev["other_elf"]
    target = ModeTarget(
        prev["mac"],
        prev["boot"],
        desired,
        first if csi else second,
        second if csi else first,
    )
    info = ModeInfo(**prev)
    op = f"{i + 100:016x}"
    obs = replace(
        info,
        running=desired,
        running_elf=second,
        other_elf=first,
        boot=f"{i:016x}",
        last_op=op,
    )
    return asdict(
        ModeResult(
            target, op, "confirmed", info, obs, commit_ack=True, confirmation_ack=True
        )
    )


def _frame(raw, model, delay):
    crc = f"{zlib.crc32(raw):08x}"
    receipt = (
        f"IQ8CHAIN 179456 step 25 ready 47011 64554 dma 64552 stop 179456 cycles {PAIRS * 12} "
        f"missing 0 check 1 signature 1 primed 0 staged 1 1600 14 2304 status ESP_OK crc {crc}"
        if model == "C5"
        else f"DATA 179456 {crc} 90 1 8973 179454"
    )
    return dict(
        anchor=True,
        verified=True,
        receipt=receipt,
        bytes=len(raw),
        payload_sha256=hashlib.sha256(raw).hexdigest(),
        rx_ctrl_us=131123,
        callback_us=204806,
        proxy_us=204806 + delay,
        proxy_delay_us=delay,
        proxy_calibrated=False,
        **verify_capture(raw, receipt, PAIRS, RATE),
    )


class MockAnchor:
    def __init__(self, fault=None):
        self.fault = fault
        self.calls = 0

    def supports(self, doc):
        return bool(quiet_plan(doc))

    def check(self, doc):
        plan = quiet_plan(doc)
        before = {}
        for i, (mac, model) in enumerate(
            zip(
                [plan["tx"], *plan["rx"]],
                [plan.get("tx_model", "S31"), *receiver_models(plan)],
                strict=True,
            ),
            1,
        ):
            before[mac] = asdict(
                ModeInfo(
                    mac, f"{i:016x}", "csi", *QUIET[model][:2], "valid", True, None
                )
            )
        return {"plan": plan, "before": before, "next_round": 17}

    def execute(self, doc, pre, *, run_id, authorized, owns_lease, reserve, save):
        assert self.check(doc) == pre and authorized() and owns_lease()
        plan, prior = pre["plan"], pre["before"]
        rx = plan["rx"]
        switched = {mac: _change(prior[mac], i) for i, mac in enumerate(rx, 10)}
        report = {**pre, "run_id": run_id, "restored": False, "switch": switched}
        reserve(deepcopy(report))
        self.calls += 1
        self.payloads = {mac: bytes([6, i]) * PAIRS for i, mac in enumerate(rx, 1)}
        receivers = {
            mac: _frame(self.payloads[mac], model, DELAY_US - plan["rx_lead_us"] + 12)
            for mac, model in zip(rx, receiver_models(plan), strict=True)
        }
        events = [
            ("R", 0),
            *(
                (key, t)
                for key, t in zip(LABELS, plan["schedule_us"], strict=True)
                if t
            ),
        ]
        times = []
        for i, (label, t) in enumerate(events):
            target = DELAY_US + t + (190 if plan.get("tx_origin") else 0) if i else 0
            times.append(
                {
                    "kind": label[0],
                    "slot": int(label[1]) if label.startswith("D") else 0,
                    "seq": i,
                    "scheduled_us": target,
                    "submitted_us": target,
                    "callback_us": target + 190,
                }
            )
        count = len(times)
        shot = {
            "round_no": 17,
            "run_id": UUID(run_id).hex,
            "plan_hash": fingerprint(plan),
            "members": {
                plan["tx"]: prior[plan["tx"]]["boot"],
                **{m: s["observed"]["boot"] for m, s in switched.items()},
            },
            "sent": True,
            "token_sha256": "a" * 64,
            "trigger_verified": True,
            "same_event_verified": False,
            "aligned": False,
            "receivers": receivers,
            "tx_status": f"@ISTAT 17 done {count} {count} {count} - home",
            "times": times,
            "tx_latency": [
                f"@ILAT 17 {i} {e['submitted_us'] + 1} {e['submitted_us'] + 3} {e['callback_us']}"
                for i, e in enumerate(times)
            ],
        }
        report.update(round=shot, storage_confirmed=False, recovery_deferred=True)
        if self.fault == "partial":
            self.payloads[rx[1]] = self.payloads[rx[1]][:-13]
            receivers[rx[1]].update(verified=False, bytes=len(self.payloads[rx[1]]))
            shot.update(trigger_verified=False)
        if self.fault == "wrong_round":
            shot.update(round_no=18)
        if self.fault == "late":
            times[-1]["callback_us"] += 600
            shot.pop("tx_latency")
        if self.fault == "timeout":
            shot.update(
                trigger_verified=False,
                tx_status=f"@ISTAT 17 failed 2 2 {count} TIMEOUT home",
                times=[],
                failed_times=[
                    "@ITIME 17 0 R 0 0 0 0 742 1",
                    "@ITIME 17 1 A 0 1 51742 51743 55981 1",
                ],
            )
            shot.pop("tx_latency")
        if self.fault == "missed":
            self.payloads.pop(rx[1])
            receivers[rx[1]] = {"anchor": False, "verified": False}
            shot.update(trigger_verified=False)
        if self.fault == "crc":
            self.payloads[rx[0]] = self.payloads[rx[0]][::-1]
        save(deepcopy(report), self.payloads)
        report.pop("recovery_deferred")
        report["storage_confirmed"] = True
        if self.fault == "changed":
            shot["token_sha256"] = "b" * 64
        back = {m: _change(switched[m]["observed"], i) for i, m in enumerate(rx, 20)}
        after = {**prior, **{m: v["observed"] for m, v in back.items()}}
        if self.fault == "reboot":
            after[plan["tx"]] = {**prior[plan["tx"]], "boot": "a" * 16}
        report.update(recovery=back, after=after, restored=True)
        return report


def run(hub, *, dual=True, fault=None, rig=None, s31_callback=False):
    service = hub.app.state.iq_recording
    mock = service.anchor = MockAnchor(fault)
    _, body = setup(hub) if dual else mixed(hub)
    if s31_callback:
        body["plan"]["sync"]["tx_origin"] = "reference_callback"
    if rig:
        service.anchor = rig.adapter
        boards = (rig.a, rig.b, rig.tx) if dual else (rig.tx, rig.a, rig.b)
        with service.store.transaction(True) as cx:
            cx.executemany(
                "UPDATE device SET physical_id=? WHERE firmware_id=?",
                [(board.mac, i) for i, board in enumerate(boards)],
            )
    elif not dual:
        body["plan"]["tx_slots"] = body["plan"]["tx_slots"][:1]
    record = publish(hub, body)
    base = "iq/stations/" + record["station_ids"][0]
    data = {"plan_hash": record["plan_hash"], "transmission_confirmed": True}
    first = checked(hub.post(base + "/prepare", headers=headers(uid()), json=data))
    assert first["bytes_per_round"] == 4 * PAIRS
    token = first["confirmation_id"]
    result = checked(
        hub.post(
            base + "/start",
            headers=headers(uid()),
            json={**data, "confirmation_id": token, "position_confirmed": True},
        )
    )
    service.pool.submit(lambda: None).result(timeout=15)
    url = "iq/runs/" + result["run_id"]
    assert (rig.tx.calls.count("IGO") if rig else mock.calls) == 1
    return url, checked(hub.get(url)), mock


def test_timeout_with_two_intact_windows_never_implies_success(hub):
    from csi_lab.iq_anchor_archive import transmission_failure

    url, row, _ = run(hub, fault="timeout")
    assert (
        row["state"] == "incomplete" and row["error"] == "IQ_ANCHOR_TRIGGER_UNVERIFIED"
    )
    assert row["transmission"] == {
        "queued": 2,
        "acked": 2,
        "planned": 6,
        "fault": "TIMEOUT",
    }
    for lane in (1, 2):
        assert checked(hub.get(url + f"/preview?round_no=1&lane={lane}"))["verified"]
    assert hub.get(url + "/export?research=true").status_code == 409
    for status in [
        "@ISTAT 17 failed 2 3 6 TIMEOUT home",
        "@ISTAT 17 failed 2 2 5 TIMEOUT home",
        "@ISTAT 18 failed 2 2 6 TIMEOUT home",
        "@ISTAT 17 failed 2 2 6 TIMEOUT held",
    ]:
        row["recovery"]["anchor"]["round"]["tx_status"] = status
        assert transmission_failure(row) is None


@pytest.mark.parametrize("dual", [True, False])
def test_only_research_after_queued_round(hub, tmp_path, dual):
    url, row, mock = run(hub, dual=dual)
    assert row["state"] == "pending_review", row["error"]
    assert row["recovery"]["recovery"] == "confirmed"
    anchor = row["recovery"]["anchor"]
    assert anchor["trigger_verified"] and not anchor["same_event_verified"]
    assert [s["lane"] for s in row["segments"]] == [1, 2]
    for i, raw in enumerate(mock.payloads.values(), 1):
        preview = checked(hub.get(url + f"/preview?round_no=1&lane={i}"))
        assert preview["verified"] and not preview["order_verified"]
        assert preview["sha256"] == hashlib.sha256(raw).hexdigest()
    assert hub.get(url + "/preview?round_no=2").status_code == 404
    assert hub.get(url + "/export").status_code == 409
    rejected(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted"},
        ),
        409,
        "IQ_ANCHOR_UNVERIFIED",
    )
    data = hub.get(url + "/export?research=true")
    assert data.status_code == 200
    path = tmp_path / "result.h5"
    path.write_bytes(data.content)
    m, parts = iq_h5.read_package(io.BytesIO(data.content))
    assert m["source"] == "scheduled" and m["purpose"] == "research"
    assert "client_id" not in m and "session_version" not in m["snapshot"]
    assert [p[0] for p in sorted(parts, key=lambda x: x[1]["lane"])] == list(
        mock.payloads.values()
    )
    report = iq_replay.describe(path)
    assert not report["same_event_verified"] and not report["relative_fit_supported"]
    assert [s["receiver"] for s in report["segments"]] == [1, 2]
    assert [s["role"] for s in report["segments"]] == [
        r["role"] for r in row["snapshot"]["lanes"]
    ]
    assert [s["model"] for s in report["segments"]] == (
        ["C5", "C5"] if dual else ["C5", "S31"]
    )
    assert all(not s["events"] and not s["order_verified"] for s in report["segments"])
    checked(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "rejected", "note": "位置错误"},
        )
    )
    assert hub.get(url + "/export?research=true").status_code == 200


@pytest.mark.parametrize(
    "dual,s31_callback", [(True, False), (True, True), (False, False)]
)
def test_uart_simulator_through_published_station(
    hub, tmp_path, dual, s31_callback, monkeypatch
):
    from contextlib import closing

    from test_iq_capture_anchor import Lab

    models = ("S31", "C5", "C5") if dual else ("C5", "C5", "S31")
    with closing(Lab(models)) as rig:
        execute = rig.adapter.execute

        def record_reservation(*args, reserve, **kwargs):
            def checkpoint(report):
                reserve(report)
                rig.reserve(report)

            return execute(*args, reserve=checkpoint, **kwargs)

        monkeypatch.setattr(rig.adapter, "execute", record_reservation)
        url, row, _ = run(hub, dual=dual, rig=rig, s31_callback=s31_callback)
        assert row["state"] == "pending_review", row["error"]
        assert row["recovery"]["anchor"]["round"]["round_no"] == 1
        if s31_callback:
            assert "IREADY" in [cmd for _, cmd in rig.history]
            assert rig.tx.calls.count("IPREPC") == 1 and "IPREP" not in rig.tx.calls
            assert rig.a.arm_delay == rig.b.arm_delay == 49900
            arm = row["recovery"]["anchor"]
            assert (
                arm["storage_confirmed"] and arm["restored"] and arm["trigger_verified"]
            )
            assert [e["scheduled_us"] for e in arm["round"]["times"]] == [
                0,
                51120,
                52120,
                53620,
                54620,
                57120,
            ]
            assert hub.get(url + "/export").status_code == 409
        data = hub.get(url + "/export?research=true")
        assert data.status_code == 200
        path = tmp_path / "wire.h5"
        path.write_bytes(data.content)
        preview = iq_replay.describe(path)
        assert [s["model"] for s in preview["segments"]] == list(models[1:])
        assert not preview["same_event_verified"]
        assert rig.tx.tag.encode() not in data.content


@pytest.mark.parametrize(
    "fault,ok",
    [
        ("partial", [1]),
        ("missed", [1]),
        ("crc", [2]),
        ("late", [1, 2]),
        ("reboot", [1, 2]),
        ("changed", [1, 2]),
        ("wrong_round", []),
    ],
)
def test_interrupted_keeps_each_delivered_byte_and_only_draws_valid_lanes(
    hub, fault, ok
):
    from csi_lab import iq_archive

    url, row, mock = run(hub, fault=fault)
    assert row["state"] == "incomplete"
    assert hub.get(url + "/export?research=true").status_code == 409
    assert [
        n for n in (1, 2) if hub.get(url + f"/preview?lane={n}").status_code == 200
    ] == ok
    store = hub.app.state.store
    with store.transaction() as cx:
        for seg in row["segments"]:
            lane = row["snapshot"]["lanes"][seg["lane"] - 1]
            raw = mock.payloads[lane["mac"]]
            assert iq_archive._raw(store, cx, seg) == raw
            assert seg["metadata"]["byte_count"] == len(raw)
        if fault == "partial":
            m = row["segments"][1]["metadata"]
            assert (
                m["missing_bytes"] == 13
                and m["gap_location"] == "unknown"
                and m["valid_range"] == [0, 0]
            )
        if fault == "missed":
            assert len(row["segments"]) == 1
    if fault in ("reboot", "changed"):
        assert row["recovery"]["recovery"] == "isolated"
    if fault == "late":
        assert not row["recovery"]["anchor"]["trigger_verified"]


def test_anchor_h5_cannot_be_relabelled_or_swapped(hub, tmp_path):
    url, _, _ = run(hub)
    payload = hub.get(url + "/export?research=true").content
    m, parts = iq_h5.read_package(io.BytesIO(payload))
    for i, edit in enumerate(
        (
            lambda m, p: m.update(source="listen"),
            lambda m, p: m.update(source="offline"),
            lambda m, p: m.update(purpose="reviewed_snapshot"),
            lambda m, p: m.update(state="accepted"),
            lambda m, p: m.update(sample_sync_verified=True),
            lambda m, p: m.update(same_event_verified=True),
            lambda m, p: m["snapshot"]["lanes"].reverse(),
            lambda m, p: m["snapshot"]["preflight"]["initial"].update(next_round=1),
            lambda m, p: m["quality"][p[0][1]["item_id"]].update(clip_ratio=1.0),
            lambda m, p: m["recovery"].update(recovery="isolated"),
            lambda m, p: m["recovery"]["anchor"].update(restored=False),
            lambda m, p: m["recovery"]["anchor"]["round"]["times"][1].update(
                callback_us=0
            ),
            lambda m, p: m["recovery"]["anchor"]["round"].update(token_sha256="b" * 64),
            lambda m, p: p[0][1].update(order="IQ"),
            lambda m, p: p[1][1].update(lane=p[0][1]["lane"]),
            lambda m, p: p[1][1]["board_receipt"].update(verified=False),
            lambda m, p: p.pop(),
        )
    ):
        manifest, segments = deepcopy((m, parts))
        edit(manifest, segments)
        path = tmp_path / f"tampered-{i}.h5"
        iq_h5.write_package(path, manifest, segments)
        with pytest.raises(ValueError):
            iq_replay.describe(path)


def test_durable_checkpoint_is_consumed_only_after_exact_readback(hub, monkeypatch):
    from csi_lab import objects

    read = objects.load
    attempts = []

    def changed(store, obj):
        attempts.append(obj["sha256"])
        raw = read(store, obj)
        return raw[:-1] if len(attempts) == 2 else raw

    monkeypatch.setattr(objects, "load", changed)
    url, row, mock = run(hub)
    assert row["state"] == "incomplete"
    assert len(row["segments"]) == 2
    assert len(attempts) == 2 and mock.calls == 1
    assert row["recovery"]["recovery"] == "isolated"
    assert not row["recovery"]["anchor"]["storage_confirmed"]
    assert hub.get(url + "/export?research=true").status_code == 409
