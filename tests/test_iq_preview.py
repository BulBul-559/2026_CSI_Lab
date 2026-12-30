import io

from test_hub import hub as hub_fixture
from test_iq_plans import PREVIEW, PUBLISH, checked, experiment, headers, uid

from csi_lab.signal.iq_h5 import read_capture
from tools.acceptance.support import client

hub = hub_fixture
PATH = "iq/preview?order=IQ&rate_hz=20000000&center_hz=2462000000"
RAW = bytes(range(256)) * 100
BINARY = {"content-type": "application/octet-stream"}


def submit(hub, suffix="", raw=RAW):
    return hub.post(PATH + suffix, content=raw, headers=BINARY)


def test_iq_preview_does_not_collect(hub):
    before = hub.get("snapshot").json()
    denied = client(hub.app)
    assert submit(denied).status_code == 401
    reply = submit(hub)
    assert reply.status_code == 200
    data = reply.json()
    assert data["sample_count"] == len(RAW) // 2 and not data["verified"]
    assert not data["order_verified"] and data["quality"]["clip_ratio"] > 0
    assert len(data["waveform"]["i_max"]) <= 768
    assert len(data["stft"]["dbfs"]) <= 128
    assert submit(hub, "&checksum=" + data["crc32"]).json()["verified"]
    response = submit(hub, "&export=true")
    assert response.status_code == 200
    raw, meta = read_capture(io.BytesIO(response.content))
    assert raw == RAW and not meta["order_verified"] and meta["source"] == "offline"
    after = hub.get("snapshot").json()
    for key in ("event_id", "session", "active_run", "pending_review"):
        assert after[key] == before[key]


def test_iq_bad_input(hub):
    for raw in [b"", b"abc"]:
        assert submit(hub, raw=raw).json()["error"]["code"] == "IQ_LENGTH"
    assert (
        submit(hub, "&checksum=deadbeef").json()["error"]["code"]
        == "IQ_DIGEST_MISMATCH"
    )
    assert hub.post(PATH, json={}).status_code == 415
    assert (
        hub.post(PATH.replace("IQ", "XY"), content=RAW, headers=BINARY).status_code
        == 422
    )
    assert (
        hub.post(
            PATH, content=b"a", headers={**BINARY, "content-length": "16777216"}
        ).status_code
        == 413
    )
    gate = hub.app.state.iq_slots
    with gate, gate:
        assert submit(hub).status_code == 503


def test_iq_zero_bs_management_and_map(hub):
    body = experiment(hub)
    body["plan_hash"] = checked(hub.post(PREVIEW, json=body))["plan_hash"]
    plan = checked(hub.post(PUBLISH, json=body, headers=headers(uid())))
    tasks = checked(hub.get("manage/tasks?job_id=" + body["job_id"]))
    assert tasks["total"] == 1 and tasks["items"][0]["signal_kind"] == "iq"
    assert tasks["items"][0]["tx_site_id"] is None
    scene = checked(hub.get("plans/" + plan["plan_version_id"] + "/map"))
    assert not scene["tx"] and scene["tx_sites"] == [] and scene["stations"]
