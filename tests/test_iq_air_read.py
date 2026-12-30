"""A wired TX and one C5 with frozen bytes. No real ports or radio."""

import json
import struct
import zlib
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from test_iq_anchor import Board
from test_iq_retained import _saved

from tools.acceptance import iq_air_read as air
from tools.acceptance import iq_anchor as anchor


def _session(tmp_path, fault=None, *, window=None):
    board, outcome, _ = _saved(tmp_path)
    relay = Board(0)
    plan = {
        "tx": "000000000002",
        "rx": [board.mac],
        "retained_bench": True,
        "no_announce": True,
    }
    outcome.update(
        trigger_verified=True, plan_hash=anchor.fingerprint(plan), run_id="a" * 32
    )
    report = {
        "round": outcome,
        "plan": plan,
        "storage_confirmed": True,
        "recovery_deferred": True,
        "run_id": outcome["run_id"],
        "air_probe": {
            "via": relay.mac,
            "leaf": board.mac,
            "before": asdict(relay.initial),
            "ttl_ms": air.TTL_MS,
            "scope": "ch11-frozen-three-blocks/1",
        },
    }
    if window is not None:
        report["air_probe"].update(ttl_ms=30000, scope=air.WINDOW_SCOPE)
        relay.read = window.read
    uart = board.write
    local = relay.write
    state = SimpleNamespace(connected=False, queries=[], valid=True)

    def wired(raw):
        verb, tail = raw.decode().strip().split(" ", 1) if b" " in raw else ("", "")
        if verb not in ("IHLINK", "IHOFF"):
            return uart(raw)
        board.calls.append(verb)
        key = f"{board.boot} 1 {board.crc}"
        ttl = report["air_probe"]["ttl_ms"]
        assert tail == (f"{key} {relay.mac} {ttl}" if verb == "IHLINK" else key)
        state.connected = verb == "IHLINK"
        line = f"@{verb} 1 {tail}" + (" READY" if state.connected else "")
        if fault == verb:
            line = "unexpected response"
        board.pending = (line + "\n").encode()
        return len(raw)

    def wireless(raw):
        if raw.startswith(b"MINFO"):
            return local(raw)
        assert state.connected
        verb, boot, leaf, cmd = raw.decode().strip().split(" ", 3)
        assert (verb, boot, leaf) == ("WBR", relay.boot, board.mac)
        state.queries.append(cmd)
        if cmd.startswith("IHWINDOW "):
            answer = window.reply(cmd, board) + "\n"
        elif cmd.startswith("IHPART "):
            _, b, r, c, tag, index = cmd.split()
            assert (b, r, c) == (board.boot, "1", board.crc)
            i = int(index)
            offset = i * 48
            chunk = board.raw[offset : offset + 48]
            header = struct.pack(
                "<4s16sIII", b"IQB1", bytes.fromhex(tag), i, offset, len(chunk)
            )
            packet = header + struct.pack("<I", zlib.crc32(header + chunk)) + chunk
            if fault == "tail" and i == 7477:
                packet = packet[:-1]
            if fault == "channel" and i == 3739:
                packet = packet[:-1] + bytes([packet[-1] ^ 1])
            if fault == "renew":
                state.valid = False
            if fault == "reset":
                relay.error = "reboot"
            answer = f"@IHPART 1 {packet.hex()}\n"
        else:
            assert cmd.startswith(("IHOLD ", "IHCHECK "))
            uart((cmd + "\n").encode())
            answer = board.pending.decode()
            board.pending = b""
            if fault == "checksum" and cmd.startswith("IHCHECK "):
                answer = answer[:-2] + "\n"
        address = "123456789abc" if fault == "leaf" else board.mac
        relay.pending = f"@WBR {address} {answer}".encode()
        if fault == "drop":
            raise TimeoutError
        return len(raw)

    board.write = wired
    relay.write = wireless

    def finish():
        anchor._finish_retained(
            [board.ep], tmp_path, report, bridge=relay.ep, allowed=lambda: state.valid
        )

    return board, state, report, finish


def test_read_three_air_blocks_before_one_wired_release(tmp_path):
    board, state, report, finish = _session(tmp_path)
    finish()
    assert "recovery_deferred" not in report and not board.held
    proof = report["air_result"]
    assert proof["verified"] and proof["closed"] and not proof["full_transfer"]
    assert proof["stage"] == "done" and 0 < proof["link_elapsed_ms"] < 15000
    assert [(r["index"], r["bytes"]) for r in proof["blocks"]] == [
        (0, 48),
        (3739, 48),
        (7477, 16),
    ]
    assert not state.connected and len(state.queries) == 7
    assert [c for c in board.calls if c in {"IHLINK", "IHOFF", "IHFREE"}] == [
        "IHLINK",
        "IHOFF",
        "IHFREE",
    ]
    held = json.loads((tmp_path / "before-release.json").read_bytes())
    assert held["air_result"] == proof and not held["retention"][board.mac]["released"]
    assert report["retention"][board.mac]["released"]


@pytest.mark.parametrize(
    "fault",
    [
        "IHLINK",
        "IHOFF",
        "leaf",
        "drop",
        "channel",
        "tail",
        "reset",
        "renew",
        "checksum",
    ],
)
def test_bridge_failure_keeps_original_bytes_and_prevents_release(tmp_path, fault):
    board, state, report, finish = _session(tmp_path, fault)
    finish()
    assert report["error"] == "AIR_CHECK_UNCONFIRMED" and report["recovery_deferred"]
    assert not report["air_result"]["verified"] and board.held
    air = report["air_result"]
    assert air["stage"] != "done"
    if fault == "IHLINK":
        assert air["stage"] == "open" and air["failure"] == "ValueError"
    if fault == "IHOFF":
        assert air["stage"] == "close" and not air["closed"]
    assert not state.connected and "IHFREE" not in board.calls
    assert board.calls.count("IHLINK") == board.calls.count("IHOFF") == 1
    assert len(state.queries) <= 7
    assert (tmp_path / (board.mac + ".iq8")).read_bytes() == board.raw
    assert not (tmp_path / "before-release.json").exists()


@pytest.mark.parametrize(
    "bad", ["stop", "failed_tx", "plan", "outcome", "epoch", "storage", "file"]
)
def test_no_radio_before_verified_stop_and_durable_storage(tmp_path, bad):
    board, state, report, finish = _session(tmp_path)
    if bad == "stop":
        report["round"]["stop_unconfirmed"] = True
    if bad == "failed_tx":
        report["round"]["trigger_verified"] = False
    if bad == "plan":
        report["plan"]["tx"] = "111111111111"
    if bad == "outcome":
        report["round"]["run_id"] = "b" * 32
    if bad == "epoch":
        state.valid = False
    if bad == "storage":
        report["storage_confirmed"] = False
    if bad == "file":
        (tmp_path / (board.mac + ".iq8")).write_bytes(b"short")
    finish()
    assert not state.queries and "IHLINK" not in board.calls
    # A failed but definitively stopped transmission can still have a good
    # wired capture. Existing SAVE semantics permit that release without RF.
    assert board.held is (bad != "failed_tx")
    assert "air_result" not in report or not report["air_result"]["verified"]
