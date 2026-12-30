"""IQ-140 temporary Hub and deterministic in-memory capture, no radio activity."""

import io
import zlib
from threading import Event

import pytest
from test_hub import auth, client, headers
from test_hub import hub as hub_fixture
from test_iq_capture import lab as lab_fixture
from test_iq_modes import setup as modes
from test_iq_modes import submit
from test_iq_plans import experiment, publish
from test_layouts import rejected
from test_management import impact, recycle
from test_plans import checked

from csi_lab import control, iq_recording
from csi_lab.http import Problem
from csi_lab.iq_capture import CaptureError, local_adapter
from csi_lab.signal.iq_h5 import read_package
from csi_lab.store import encode, one, uid

hub = hub_fixture
lab = lab_fixture
MAC = "0123456789ab"


class Adapter:
    def __init__(self, service):
        self.service = service
        self.boot = "1" * 16
        self.silence = True
        self.armed = Event()
        self.fault = None
        self.ack = []
        self.acquired = []

    def choices(self):
        return [(MAC, "s31-iq8-20m-179456", 2462000000)]

    def preflight(self, d, p, hz):
        return {
            "physical_id": d["physical_id"],
            "board": d["model"],
            "profile": p["id"],
            "boot_id": self.boot,
            "application": "csi",
            "sample_count": p["sample_count"],
            "sample_rate_hz": p["sample_rate_hz"],
            "order": "QI",
            "order_verified": False,
            "silence_verified": self.silence,
            "center_hz": hz,
            "iq_elf": "a" * 64,
        }

    def batch(self, pre, stop, rounds):
        assert self.service.authorized()
        self.armed.set()
        for n in range(1, rounds + 1):
            raw = bytes((n, 8)) * pre["sample_count"]
            meta = {
                **pre,
                "boot_id": "2" * 16,
                "round": n,
                "application": "iq",
                "receipt": f"DATA 179456 {zlib.crc32(raw):08x} 42 1 8973 179456",
            }
            if self.fault == "stop":
                assert stop.wait(10)
                assert self.service.owns_lease() and not self.service.authorized()
                raise CaptureError("已停止", meta=meta, raw=raw[:128])
            if n == 2:
                if self.fault == "crc":
                    raw = raw[::-1]
                if self.fault == "boot":
                    meta["boot_id"] = pre["boot_id"]
                if self.fault == "identity":
                    meta["physical_id"] = "a" * 12
                if self.fault == "short":
                    return
            self.acquired.append(raw)
            yield raw, meta
            with self.service.store.transaction() as cx:
                assert one(
                    cx,
                    "SELECT 1 FROM iq_segment WHERE run_id=? AND round_no=?",
                    self.service.current[0]["run_id"],
                    n,
                )
            self.ack.append(n)
        if self.fault == "restore":
            raise CaptureError("恢复失败", meta={"recovery": "isolated"})
        meta.update(recovery="restored", restored_boot_id="3" * 16)


class Trial:
    def __init__(self, hub, *, source="listen", rounds=3):
        self.c = hub
        self.service = hub.app.state.iq_recording
        self.adapter = self.service.adapter = Adapter(self.service)
        with self.service.store.transaction(True) as cx:
            cx.execute("UPDATE device SET physical_id=? WHERE firmware_id=2", (MAC,))
        body = experiment(hub, source)
        body["plan"]["capture"]["rounds"] = rounds
        record = publish(hub, body)
        self.stations = f"iq/plans/{record['plan_version_id']}/stations"
        self.station = "iq/stations/" + record["station_ids"][0]
        self.confirm = {"plan_hash": record["plan_hash"]}

    def prepare(self):
        return self.c.post(
            self.station + "/prepare", headers=headers(uid()), json=self.confirm
        )

    def options(self):
        pre = checked(self.prepare())
        return {
            "headers": headers(uid()),
            "json": {
                **self.confirm,
                "position_confirmed": True,
                "confirmation_id": pre["confirmation_id"],
            },
        }

    def start(self, options=None):
        return self.c.post(self.station + "/start", **(options or self.options()))

    def result(self, url):
        self.service.pool.submit(lambda: None).result(timeout=10)
        return checked(self.c.get(url))


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_real_adapter_with_simulated_port_and_archive_guard(hub, lab):
    service = hub.app.state.iq_recording
    service.adapter = local_adapter(
        lab.modes,
        lab.approvals,
        authorized=service.authorized,
        owns_lease=service.owns_lease,
    )
    with service.store.transaction(True) as cx:
        slot = 0 if lab.model == "C5" else 2
        cx.execute(
            "UPDATE device SET physical_id=?,alias='独立接收' WHERE firmware_id=?",
            (lab.mac, slot),
        )
        d = one(cx, "SELECT device_id FROM device WHERE firmware_id=?", slot)
    body = experiment(hub)
    body["plan"].update(silence="window", center_hz=lab.center)
    body["plan"]["capture"]["rounds"] = 2
    body["plan"]["rx"][0].update(device=d["device_id"], profile=lab.profile["id"])
    record = publish(hub, body)
    base = "iq/stations/" + record["station_ids"][0]
    confirmation = {"plan_hash": record["plan_hash"]}
    prepare = checked(
        hub.post(base + "/prepare", headers=headers(uid()), json=confirmation)
    )
    assert lab.commands == ["MINFO"]
    run = checked(
        hub.post(
            base + "/start",
            headers=headers(uid()),
            json={
                **confirmation,
                "confirmation_id": prepare["confirmation_id"],
                "position_confirmed": True,
            },
        )
    )
    service.pool.submit(lambda: None).result(timeout=10)
    url = "iq/runs/" + run["run_id"]
    saved = checked(hub.get(url))
    assert saved["state"] == "pending_review", saved["error"]
    assert (
        saved["snapshot"]["device_name"] == "独立接收"
        and saved["recovery"]["recovery"] == "confirmed"
    )
    assert lab.device.running == "csi" and lab.commands.count("MCOMMIT") == 2
    assert len(saved["segments"]) == 2
    assert [s["metadata"]["board_receipt"]["round"] for s in saved["segments"]] == [
        1,
        2,
    ]
    assert saved["segments"][0]["asset_id"] == saved["segments"][1]["asset_id"]
    manifest, parts = read_package(
        io.BytesIO(hub.get(url + "/export?research=true").content)
    )
    assert manifest["snapshot"]["model"] == lab.model
    assert [part for part, _ in parts] == [lab.raw] * 2
    job = "jobs/" + body["job_id"]
    check = impact(hub, job)
    assert "IQ" in check["blocked"]
    rejected(recycle(hub, job, check), 409, "IN_USE")


def test_multiround_export_review_and_replay(hub):
    t = Trial(hub)
    plan = checked(hub.get(t.stations))
    assert plan["available"] and plan["plan_hash"] == t.confirm["plan_hash"]
    site = plan["items"][0]
    assert site["latest"] is None
    rx = site["rx"][0]
    assert rx["device_name"] and rx["code"] == "U0" and rx["xyz_m"] == [0, 2, 1]
    opts = t.options()
    assert not t.adapter.armed.is_set()
    started = checked(t.start(opts))
    assert checked(t.start(opts)) == started
    rejected(t.start({**opts, "headers": headers(uid())}), 409, "IQ_CONFIRM")
    url = "iq/runs/" + started["run_id"]
    row = t.result(url)
    assert row["state"] == "pending_review", row["error"]
    assert row["rounds"] == 3 and t.adapter.ack == [1, 2, 3]
    assert row["recovery"] == {"recovery": "restored", "restored_boot_id": "3" * 16}
    assert row["segments"][0]["quality"]["warnings"]
    rejected(t.prepare(), 409, "IQ_REVIEW_REQUIRED")
    wave = checked(hub.get(url + "/preview?round_no=2"))
    assert wave["verified"] and not wave["order_verified"]
    assert wave["quality"] == row["segments"][1]["quality"]
    assert wave["sha256"] == row["segments"][1]["metadata"]["sha256"]
    assert wave["order"] == "QI"
    rejected(hub.get(url + "/preview?round_no=4"), 404, "NOT_FOUND")
    body = {"decision": "accepted", "note": "联合通过"}
    rejected(
        hub.post(url + "/review", headers=headers(uid(), 1), json=body),
        412,
        "VERSION_CONFLICT",
    )
    reviewed = checked(
        hub.post(url + "/review", headers=headers(uid(), row["version"]), json=body)
    )
    assert reviewed["state"] == "accepted"
    assert checked(hub.get(t.stations))["items"][0]["latest"]["state"] == "accepted"
    exported = hub.get(url + "/export")
    assert exported.status_code == 200
    manifest, parts = read_package(io.BytesIO(exported.content))
    assert manifest["source"] == "listen" and manifest["bs"] == []
    assert manifest["reviews"][0]["note"] == "联合通过"
    assert [raw for raw, _ in parts] == t.adapter.acquired
    with t.service.store.transaction() as cx:
        for table in ("run", "package", "item", "quality"):
            assert not one(cx, f"SELECT 1 FROM {table}")
        assert not one(cx, "PRAGMA foreign_key_check")


def test_rejected_retake_preserves_review_and_earlier_history(hub):
    t = Trial(hub)
    first = t.result("iq/runs/" + checked(t.start())["run_id"])
    url = "iq/runs/" + first["run_id"]
    reviewed = checked(
        hub.post(
            url + "/review",
            headers=headers(uid(), first["version"]),
            json={"decision": "rejected", "note": "有干扰"},
        )
    )
    assert reviewed["state"] == "rejected"
    rejected(hub.get(url + "/export"), 409, "IQ_RESEARCH_ONLY")
    manifest, _ = read_package(
        io.BytesIO(hub.get(url + "/export?research=true").content)
    )
    assert manifest["state"] == "rejected" and manifest["purpose"] == "research"
    assert checked(hub.get(t.stations))["items"][0]["latest"]["state"] == "rejected"
    second = t.result("iq/runs/" + checked(t.start())["run_id"])
    assert second["state"] == "pending_review"
    assert second["snapshot"]["previous_run_id"] == first["run_id"]
    history = t.station + "/runs"
    page = checked(hub.get(history + "?limit=1"))
    assert page["has_more"] and page["next_cursor"] == second["run_id"]
    previous = checked(hub.get(history + "?before=" + page["next_cursor"]))
    assert not previous["has_more"] and previous["items"][0]["review_note"] == "有干扰"
    assert previous["items"][0]["run_id"] == first["run_id"]
    rejected(hub.get(history + "?before=missing"), 400, "IQ_CURSOR")
    assert checked(hub.get(url + "/preview"))["verified"]


def test_corrupt_byte_blocks_review_export_and_waveform(hub):
    t = Trial(hub, rounds=1)
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    assert row["state"] == "pending_review"
    segment = row["segments"][0]
    digest = segment["metadata"]["sha256"]
    path = t.service.store.root / "objects" / digest[:2] / digest
    assert path.read_bytes() == t.adapter.acquired[0]
    path.write_bytes(b"lost")
    rejected(hub.get(url + "/preview"), 409, "IQ_DIGEST_MISMATCH")
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_DIGEST_MISMATCH")
    rejected(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted"},
        ),
        409,
        "IQ_DIGEST_MISMATCH",
    )
    assert not checked(hub.get(url))["reviews"]


@pytest.mark.parametrize(
    ("field", "change"),
    [
        ("metadata", {"center_hz": 2412000000}),
        ("metadata", {"rate_hz": 1}),
        ("metadata", {"order": "IQ"}),
        ("metadata", {"valid_range": [0, 1]}),
        ("metadata", {"gaps": [[1, 2]]}),
        ("metadata", {"crc32": "00000000"}),
        ("metadata", {"round_id": "4"}),
        ("metadata", {"segment_id": "unrelated"}),
        ("board_receipt", {"receipt": "DATA 179456 00000000 42 1 8973 179456"}),
        ("board_receipt", {"boot_id": "7" * 16}),
        ("quality", {"valid_pairs": 0}),
    ],
)
def test_archived_iq_evidence_checked_before_preview_approval_and_export(
    hub, field, change
):
    t = Trial(hub, rounds=2)
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    segment = row["segments"][1]
    # Only edit the archived claim. The original bytes and their SHA remain valid.
    if field == "board_receipt":
        segment["metadata"]["board_receipt"].update(change)
    else:
        segment[field].update(change)
    with t.service.store.transaction(True) as cx:
        cx.execute(
            "UPDATE iq_segment SET metadata=?,quality=? WHERE segment_id=?",
            (
                encode(segment["metadata"]),
                encode(segment["quality"]),
                segment["segment_id"],
            ),
        )
    rejected(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted"},
        ),
        409,
        "IQ_EVIDENCE_MISMATCH",
    )
    rejected(hub.get(url + "/preview?round_no=2"), 409, "IQ_EVIDENCE_MISMATCH")
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_EVIDENCE_MISMATCH")
    assert checked(hub.get(url + "/preview?round_no=1"))["verified"]
    assert not checked(hub.get(url))["reviews"]
    assert (
        checked(
            hub.post(
                url + "/review",
                headers=headers(uid(), row["version"]),
                json={"decision": "rejected"},
            )
        )["state"]
        == "rejected"
    )


def test_missing_middle_round_cannot_be_replaced_by_extra_round(hub):
    t = Trial(hub)
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    with t.service.store.transaction(True) as cx:
        cx.execute(
            "UPDATE iq_segment SET round_no=4 WHERE round_no=2 AND run_id=?",
            (row["run_id"],),
        )
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_DATA_GAP")
    rejected(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted"},
        ),
        409,
        "IQ_DATA_GAP",
    )


def test_paired_review_and_offline_export_need_matching_review_evidence(hub):
    t = Trial(hub, rounds=1)
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    phone = client(hub.app)
    assert phone.get(url + "/preview").status_code == 401
    assert phone.get(url + "/export?research=true").status_code == 401
    invite = checked(
        hub.post("access/invitations", json={"name": "mobile", "kind": "client"})
    )
    user = auth(phone, invite["code"], "pair")
    assert checked(phone.get(url + "/preview"))["verified"]
    checked(
        phone.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted", "note": "手机审核"},
        )
    )
    manifest, parts = read_package(io.BytesIO(phone.get(url + "/export").content))
    assert manifest["reviews"][0]["note"] == "手机审核"
    assert manifest["reviews"][0]["operator_id"] == user["operator_id"]
    assert parts[0][0] == t.adapter.acquired[0]
    with t.service.store.transaction(True) as cx:
        cx.execute("DELETE FROM iq_review WHERE run_id=?", (row["run_id"],))
    rejected(phone.get(url + "/export"), 409, "IQ_EVIDENCE_MISMATCH")
    rejected(hub.get(url + "/export?research=true"), 409, "IQ_EVIDENCE_MISMATCH")


def test_missing_config_wrong_source_unqualified_silence(hub):
    t = Trial(hub)
    t.adapter.silence = False
    rejected(t.prepare(), 409, "IQ_SILENCE")
    t.service.adapter = None
    assert not checked(hub.get(t.stations))["available"]
    rejected(t.prepare(), 409, "IQ_UNAVAILABLE")
    assert not t.adapter.armed.is_set()


@pytest.mark.parametrize(("source", "rounds"), [("scheduled", 1), ("listen", 1000)])
def test_cannot_start_planning_only_or_over_budget(hub, source, rounds):
    t = Trial(hub, source=source, rounds=rounds)
    assert not checked(hub.get(t.stations))["available"]
    rejected(t.prepare(), 409, "IQ_UNAVAILABLE")


def test_requires_local_confirmation_current_plan_and_boot(hub):
    t = Trial(hub)
    phone = client(hub.app)
    invite = checked(
        hub.post("access/invitations", json={"name": "mobile", "kind": "client"})
    )
    auth(phone, invite["code"], "pair")
    rejected(
        phone.post(t.station + "/prepare", headers=headers(uid()), json=t.confirm),
        403,
        "WRONG_SCOPE",
    )
    rejected(
        hub.post(
            t.station + "/prepare", headers=headers(uid()), json={"plan_hash": "old"}
        ),
        409,
        "PLAN_CHANGED",
    )
    opts = t.options()
    opts["json"]["position_confirmed"] = False
    rejected(t.start(opts), 422, "IQ_CONFIRM")
    opts = t.options()
    t.adapter.boot = "4" * 16
    rejected(t.start(opts), 409, "IQ_CONFIRM")
    opts = t.options()
    with t.service.store.transaction(True) as cx:
        cx.execute("UPDATE iq_confirmation SET expires_at=1")
    rejected(t.start(opts), 409, "IQ_CONFIRM")
    assert not t.adapter.armed.is_set()


@pytest.mark.parametrize(
    ("failure", "saved", "complete"),
    [
        ("identity", 2, 1),
        ("boot", 2, 1),
        ("crc", 2, 1),
        ("short", 1, 1),
        ("restore", 3, 3),
    ],
)
def test_gaps_preserve_received_objects_and_forbid_promotion(
    hub, failure, saved, complete
):
    t = Trial(hub)
    t.adapter.fault = failure
    url = "iq/runs/" + checked(t.start())["run_id"]
    row = t.result(url)
    assert row["state"] == "incomplete" and row["error"]
    assert len(row["segments"]) == saved and len(t.adapter.ack) == complete
    if saved > complete:
        rejected(hub.get(url + "/preview?round_no=2"), 409, "IQ_DATA_GAP")
    rejected(hub.get(url + "/export"), 409, "IQ_INCOMPLETE")
    rejected(
        hub.post(
            url + "/review",
            headers=headers(uid(), row["version"]),
            json={"decision": "accepted"},
        ),
        409,
        "IQ_NOT_REVIEWABLE",
    )


def test_stop_and_mutual_exclusion(hub):
    t = Trial(hub)
    _, wire, _, target = modes(hub)
    t.adapter.fault = "stop"
    url = "iq/runs/" + checked(t.start())["run_id"]
    assert t.adapter.armed.wait(5)
    rejected(submit(hub, target), 409, "MODE_BUSY")
    rejected(t.prepare(), 409, "IQ_BUSY")
    with t.service.store.transaction(True) as cx, pytest.raises(Problem) as err:
        control.reserve(cx, None, None, None, None)
    assert err.value.error["code"] == "SESSION_BUSY" and not wire.messages
    row = checked(hub.get(url))
    checked(hub.post(url + "/stop", headers=headers(uid(), row["version"]), json={}))
    row = t.result(url)
    assert row["state"] == "interrupted"
    assert row["segments"][0]["metadata"]["byte_count"] == 128
    assert not t.service.authorized() and not t.service.owns_lease()


def test_restart_isolates_queued_request_and_previous_confirmation(hub, monkeypatch):
    t = Trial(hub)
    monkeypatch.setattr(t.service, "submit", lambda *_: None)
    opts = t.options()
    url = "iq/runs/" + checked(t.start(opts))["run_id"]
    with t.service.store.transaction(True) as cx:
        iq_recording.recover(cx)
        assert not one(cx, "SELECT * FROM iq_confirmation")
    row = checked(hub.get(url))
    assert row["state"] == "interrupted" and row["error"] == "HUB_RESTARTED"
    assert checked(t.start(opts))["run_id"] == row["run_id"]
    assert not t.adapter.armed.is_set()
