"""Read-only link from a private bench export to the current IQ station.

All packages, serial responses, decoders and databases are temporary fixtures.
No device or server process is started.
"""

import zlib
from unittest.mock import patch

import pytest
from test_hub import hub as hub_fixture
from test_iq_he import _json, _make
from test_iq_plans import publish
from test_iq_replay_api import FILES, _offline
from test_iq_schedule import mixed, setup, url
from test_plans import checked

from csi_lab import iq_replay
from csi_lab.iq_station_binding import STATION_TAIL
from csi_lab.signal import iq_h5
from csi_lab.signal.iq_receipt import verify_capture
from csi_lab.store import digest, encode
from tools.acceptance import iq_he, iq_pair_h5
from tools.acceptance.iq_build_bench import PRIORITY_TAIL
from tools.acceptance.support import auth, client

hub = hub_fixture


def _mount(hub, path):
    hub.app.state.iq_files = iq_replay.mounts([path])
    return f"{FILES}/{next(iter(hub.app.state.iq_files))}/station"


def _paired(hub, root, *, dual_c5=False):
    wire, body = (setup if dual_c5 else mixed)(hub)
    if not dual_c5:
        # Match simulator identities to the chosen transmitter / receiver order.
        with hub.app.state.store.transaction(True) as cx:
            cx.execute("UPDATE device SET physical_id=NULL")
            cx.executemany(
                "UPDATE device SET physical_id=? WHERE firmware_id=?",
                [(mac, i) for i, mac in enumerate(wire.boards)],
            )
    body["plan"]["tx_slots"] = body["plan"]["tx_slots"][:1]
    record = publish(hub, body)
    document = checked(hub.get(url(record)))["document"]
    base, _, reply = _make(
        root, models=("C5", "S31"), reference_callback_us=None if dual_c5 else 1875
    )
    result = iq_he._read(base / "result.json")
    plan = result["plan"]
    if dual_c5:
        # Regenerate the second long IQ8 receipt using the C5 format.
        del plan["tx_model"], plan["rx_models"]
        a, b = plan["rx"]
        receivers = result["round"]["receivers"]
        raw = (base / f"{b}.iq8").read_bytes()
        header = receivers[a]["receipt"].rsplit(" ", 1)[0] + f" {zlib.crc32(raw):08x}"
        receivers[b].update(
            verify_capture(raw, header, 179456, 20_000_000), receipt=header
        )
    plan.update(published=document, trace_tail=list(PRIORITY_TAIL))
    result["round"]["plan_hash"] = reply["plan_hash"] = iq_he.fingerprint(plan)
    reservation = iq_he._read(base / "reservation.json")
    _json(base / "reservation.json", {**reservation, "plan": plan})
    _json(base / "result.json", result)
    exchange = base / "decoder"
    iq_he.prepare(base, exchange)
    _json(exchange / "response.json", reply)
    assert iq_he.verify(base, exchange)["same_event_verified"]
    path = root / "mounted.h5"
    iq_pair_h5.archive(base, exchange, write=path)
    return record, document, path


def _snapshot(hub):
    with hub.app.state.store.transaction() as cx:
        return {
            table: [tuple(row) for row in cx.execute(f"SELECT * FROM {table}")]
            for table in (
                "station",
                "plan_station",
                "iq_run",
                "iq_review",
                "package",
                "item",
                "event",
            )
        }


@pytest.mark.parametrize("dual_c5", [False, True])
def test_published_export_roundtrip_never_creates_progress(hub, tmp_path, dual_c5):
    assert STATION_TAIL == PRIORITY_TAIL
    record, doc, path = _paired(hub, tmp_path, dual_c5=dual_c5)
    endpoint = _mount(hub, path)
    original = path.read_bytes()
    initial = _snapshot(hub)
    with patch.object(iq_h5, "read_package", wraps=iq_h5.read_package) as read:
        answer = checked(hub.get(endpoint))
        read.assert_called_once()
    assert answer["matched"] and answer["status"] == "matched", answer
    assert answer["research_only"] and not answer["updates_progress"]
    station = answer["station"]
    assert station["plan_version_id"] == record["plan_version_id"]
    assert station["station_id"] == record["station_ids"][0]
    assert station["ordinal"] == 1 and station["task_id"] == record["task_id"]
    assert station["bs"] == "B0" and station["required"] == "same_event"
    assert station["receivers"] == [
        {"code": "U0", "role": "R1"},
        {"code": "U1", "role": "R2"},
    ]
    assert station["project_name"] and station["job_name"] and station["task_name"]
    assert hub.post(endpoint).status_code == 405
    assert checked(hub.get("iq/records"))["total"] == 0
    assert _snapshot(hub) == initial and path.read_bytes() == original
    for private in (
        doc["sha256"],
        record["plan_hash"],
        doc["station"]["tx"]["mac"],
        *(r["mac"] for r in doc["station"]["rx"]),
        tmp_path.name,
        path.name,
    ):
        assert private not in encode(answer)


def test_changed_binding_or_hidden_station_cannot_be_browsed(hub, tmp_path):
    _, doc, path = _paired(hub, tmp_path)
    endpoint = _mount(hub, path)
    first = doc["station"]["rx"][0]
    store = hub.app.state.store
    with store.transaction(True) as cx:
        cx.execute(
            "UPDATE device SET physical_id=NULL WHERE physical_id=?", (first["mac"],)
        )

    def changed():
        answer = checked(hub.get(endpoint))
        assert answer["status"] == "changed" and answer["station"] is None
        assert not answer["matched"] and not answer["updates_progress"]

    changed()
    with store.transaction(True) as cx:
        cx.execute(
            "UPDATE device SET physical_id=? WHERE firmware_id=1", (first["mac"],)
        )
    assert checked(hub.get(endpoint))["matched"]
    with store.transaction(True) as cx:
        cx.execute("UPDATE station SET skip_reason='private skip note'")
    changed()
    with store.transaction(True) as cx:
        cx.execute("UPDATE station SET skip_reason=NULL")
        cx.execute("UPDATE task SET active_plan_version_id=NULL")
    changed()
    assert hub.get(endpoint.removesuffix("/station")).status_code == 200


def test_prior_dual_bench_never_matches_by_coordinates_or_board_id(hub, tmp_path):
    _, _, path = _paired(hub, tmp_path)
    manifest, parts = iq_h5.read_package(path)
    del manifest["plan"]["published"]
    manifest["plan_hash"] = iq_he.fingerprint(manifest["plan"])
    old = tmp_path / "detached.h5"
    iq_h5.write_package(old, manifest, parts)
    endpoint = _mount(hub, old)
    answer = checked(hub.get(endpoint))
    assert answer["status"] == "unlinked" and answer["station"] is None
    assert not answer["matched"] and not answer["updates_progress"]
    assert checked(hub.get(endpoint.removesuffix("/station")))["same_event_verified"]


def test_rehashed_timing_positions_and_plan_drift_are_not_bound(hub, tmp_path):
    _, _, path = _paired(hub, tmp_path)
    for case in (
        "coordinate",
        "role",
        "hash",
        "slot",
        "order",
        "origin",
        "time",
        "delay",
        "proxy",
        "tail",
        "other",
    ):
        manifest, parts = iq_h5.read_package(path)
        plan = manifest["plan"]
        doc = plan["published"]
        station = doc["station"]
        if case == "coordinate":
            station["rx"][0]["planned_xyz_m"][1] += 0.1
        elif case == "role":
            station["rx"][1]["role"] = "private impostor"
        elif case == "hash":
            station["plan_hash"] = "0" * 64
        elif case == "slot":
            station["slots_us"] = [2150]
        elif case == "order":
            station["rx_models"].reverse()
        elif case == "origin":
            manifest["transmitter"]["tx_origin_us"] += 1
        elif case == "time":
            next(iter(manifest["events"].values()))[2]["scheduled_us"] -= 1
        elif case == "delay":
            plan["delay_us"] += 10
        elif case == "proxy":
            parts[0][1]["trigger"]["proxy_us"] += 500
        elif case == "tail":
            plan["trace_tail"][2] += 16
        elif case == "other":
            plan["client_override"] = "private impostor"
        doc["sha256"] = digest(encode(station))
        manifest["plan_hash"] = iq_he.fingerprint(plan)
        altered = tmp_path / f"{case}.h5"
        iq_h5.write_package(altered, manifest, parts)
        endpoint = _mount(hub, altered)
        answer = checked(hub.get(endpoint))
        assert answer["status"] == "mismatch" and not answer["matched"], case
        assert answer["station"] is None and "private impostor" not in encode(answer)


def test_no_binding_and_access_boundaries(hub, tmp_path):
    path = _offline(tmp_path / "offline.h5")
    endpoint = _mount(hub, path)
    answer = checked(hub.get(endpoint))
    assert answer["status"] == "unlinked" and answer["station"] is None
    assert not answer["matched"] and not answer["updates_progress"]
    assert hub.get(f"{FILES}/{'0' * 64}/station").status_code == 404
    other = client(hub.app)
    assert other.get(endpoint).status_code == 401
    invitation = checked(
        hub.post("access/invitations", json={"name": "手机", "kind": "client"})
    )
    auth(other, invitation["code"], "pair")
    assert other.get(endpoint).status_code == 403
    with hub.app.state.iq_slots, hub.app.state.iq_slots:
        assert hub.get(endpoint).status_code == 503
    path.write_bytes(b"changed")
    error = hub.get(endpoint)
    assert error.status_code == 409 and path.name not in error.text
