"""The actual bench coordinator with isolated, independent UART endpoints."""

import zlib
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest
from test_iq_wire import UART, SerialDouble

from csi_lab.hardware import iq_anchor as bench
from csi_lab.hardware.iq_mode import ModeInfo


class Board(SerialDouble):
    def __init__(self, index):
        super().__init__(UART)
        self.mac = f"123456789ab{index}"
        self.role = "csi" if index == 0 else "iq"
        self.initial = ModeInfo(
            self.mac, self.boot, self.role, self.elf, "b" * 64, "valid", True, None
        )
        self.ep = bench.Endpoint(self, self.initial)
        self.error = ""
        self.calls = []
        self.in_waiting = 0
        self.go = Event()

    def write(self, raw):
        cmd, *args = raw.decode().split()
        self.calls.append(cmd)
        if cmd == "IGO":
            self.go.set()
        if cmd == "MINFO":
            b = self.boot if self.error != "reboot" else "9" * 16
            answer = (
                f"@MODE 1 {self.mac} {b} {self.role} {self.elf} {'b' * 64} valid 1 -"
            )
        elif cmd in ("IPREP", "IPREPC"):
            assert args[:3] == [self.boot, self.mac, "1"]
            assert args[4:] == [
                "11",
                "50000",
                "5000",
                "1000",
                "2000",
                "3500",
                "4500",
                "7000",
            ]
            self.tag = args[3]
            answer = {
                "busy": "@ERR BUSY",
                "echo": raw.decode().strip(),
            }.get(self.error, f"@{cmd} 1")
        elif cmd == "IARM":
            self.arm_delay = int(args[4])
            assert args[:3] == [self.boot, "123456789ab0", "1"]
            self.tag = args[3]
            ack = 2 if self.error == "stale" else 1
            answer = f"IARMED {self.boot} {ack}\n"
            if self.error == "missed":
                answer += "ERR IARM TIMEOUT"
            else:
                answer += (
                    f"@ANCHOR 1 4294967293 150000 200000 CSI_REQUIRED\n{self.reply}"
                )
        elif cmd == "IGO":
            answer = "@IGO 2" if self.error == "lost" else "@IGO 1"
        elif cmd == "ISTOP":
            answer = "@ISTOP 1"
        elif cmd == "ISTAT":
            answer = (
                "@ISTAT 1 done 6 6 6 - home"
                if self.error != "home"
                else "@ISTAT 1 failed 1 0 6 BUSY isolated"
            )
            if self.error == "timeout":
                answer = "@ISTAT 1 failed 2 2 6 TIMEOUT home"
        elif cmd == "ITIME":
            i = int(args[0])
            target = [0, 51000, 52000, 53500, 54500, 57000][i]
            if i and "IPREPC" in self.calls and self.error != "unshifted":
                target += 120
            kind = "RADVDB"[i]
            slot = [0, 0, 1, 0, 2, 0][i]
            t = target + int(self.error == "late") * 510
            answer = f"@ITIME 1 {i} {kind} {slot} {i} {target} {t} {t + 120} 1"
        else:
            raise AssertionError(cmd)
        self.pending = (answer + "\n").encode()
        return len(raw)

    def read_until(self, delim, size):
        if self.pending.startswith((b"@ANCHOR", b"ERR IARM")):
            if self.error == "early":
                raise OSError("receiver closed")
            if not self.go.wait(0.5):
                raise TimeoutError()
        n = min(size, self.pending.find(delim) + 1)
        if n < 1:
            raise TimeoutError()
        piece, self.pending = self.pending[:n], self.pending[n:]
        return piece


def execute(
    boards,
    authorized=lambda: True,
    times=(2000, 4500),
    pairs=bench.PAIRS,
    lead=0,
    tx_origin=None,
):
    tx, *rx = boards
    for board in rx:
        board.go = tx.go
    return bench.run_once(
        tx.ep,
        [r.ep for r in rx],
        plan_hash="a" * 64,
        run_id="test",
        round_no=1,
        authorized=authorized,
        data_us=times,
        pairs=pairs,
        rx_lead_us=lead,
        tx_origin=tx_origin,
    )


def test_lead_only_changes_rx_and_keeps_timing_check():
    tx, rx = Board(0), Board(1)
    for invalid in (-1, True, 601, 499.5):
        with pytest.raises(ValueError):
            execute([tx, rx], lead=invalid)
    assert not tx.calls and not rx.calls
    report = execute([tx, rx], lead=500)
    assert not report["trigger_verified"] and rx.arm_delay == 49500
    assert report["times"][1]["scheduled_us"] == 51000


def test_short_is_an_explicit_reservation_never_a_prefix():
    assert bench.window_us(bench.SHORT_PAIRS) == 8192
    tx, a, b = Board(0), Board(1), Board(2)
    with pytest.raises(ValueError):
        execute([tx, a, b], pairs=163839)
    assert not tx.calls
    for rx in (a, b):
        rx.raw = rx.raw[:327680]
        rx.reply = (
            "IQ8CHAIN 163840 step 16 ready 46416 63862 dma 63861 stop 163842 cycles 1966104 "
            f"missing 0 check 1 signature 1 status ESP_OK crc {zlib.crc32(rx.raw):08x}"
        )
    for broken in ("step 17", "stop 163872", "cycles 1967000"):
        key = broken.split()[0]
        bad = a.reply.replace(
            {"step": "step 16", "stop": "stop 163842", "cycles": "cycles 1966104"}[key],
            broken,
        )
        with pytest.raises(ValueError):
            bench.check_window(bad, bench.SHORT_PAIRS)
    report = execute([tx, a, b], pairs=bench.SHORT_PAIRS)
    assert report["trigger_verified"]
    assert all(x["sample_count"] == 163840 for x in report["receivers"].values())
    assert not execute([Board(0), a, b])["trigger_verified"]
    assert not execute([Board(0), Board(1)], pairs=bench.SHORT_PAIRS)[
        "trigger_verified"
    ]


def test_only_one_go_and_full_drain_after_all_armed():
    boards = [Board(i) for i in range(3)]
    result = execute(boards)
    assert result["trigger_verified"] and not result["same_event_verified"]
    assert not result["aligned"] and boards[0].calls.count("IGO") == 1
    assert len({p.tag for p in boards}) == 1
    assert boards[0].tag not in str(result)
    assert all(
        p["raw"] == boards[1].raw and p["verified"]
        for p in result["receivers"].values()
    )


@pytest.mark.parametrize("fault", ["stale", "missed", "lost", "late", "home", "crc"])
def test_never_retry_or_substitute(fault):
    boards = [Board(i) for i in range(3)]
    if fault == "crc":
        boards[2].raw = boards[2].raw[::-1]
    else:
        boards[2 if fault in ("stale", "missed") else 0].error = fault
    result = execute(boards)
    assert boards[0].calls.count("IGO") == int(fault != "stale")
    assert not result["trigger_verified"]
    if fault in ("missed", "crc"):
        assert result["receivers"][boards[1].mac]["verified"]
        assert not result["receivers"][boards[2].mac]["verified"]


@pytest.mark.parametrize("fault", ["busy", "echo"])
def test_rejected_vs_unconfirmed_prepare(fault):
    tx, rx = Board(0), Board(1)
    tx.error = fault
    result = execute([tx, rx])
    assert "IGO" not in tx.calls and "IARM" not in rx.calls
    assert ("ISTOP" in tx.calls) == (fault == "echo")
    assert ("BUSY" in result["error"]) == (fault == "busy")
    assert "IPREP" in result["error"] and tx.tag not in result["error"]


def test_late_tx_reads_submitted_diagnostics_only():
    tx = Board(0)
    tx.error = "timeout"
    report = execute([tx, Board(1)])
    assert tx.calls.count("IGO") == 1 and tx.calls.count("ITIME") == 2
    assert not report["trigger_verified"] and not report["times"]
    assert len(report["failed_times"]) == 2


HELD = "@ISTAT 1 failed 2 2 6 TIMEOUT held"
HOME = HELD.replace("held", "home")
ISOLATED = HELD.replace("held", "isolated")


def test_failed_quiet_interval_ends_before_reading_callback_diagnostics(monkeypatch):
    tx, a, b = (Board(i) for i in range(3))
    b.ep = replace(b.ep, model="S31")
    b.reply = f"DATA 179456 {b.crc} 90 1 8973 179454"
    write = tx.write
    replies = iter([HELD, HELD, HOME])

    def serial(data):
        size = write(data)
        if data == b"ISTAT\n":
            tx.pending = (next(replies) + "\n").encode()
        elif data == b"ITIME 1\n":
            tx.pending = b"@ITIME 1 1 A 0 1 51120 51124 51971 1\n"
        return size

    monkeypatch.setattr(tx, "write", serial)
    report = execute([tx, a, b], lead=100, tx_origin="reference_callback")
    assert tx.calls == [
        "MINFO",
        "IPREPC",
        "IGO",
        "ISTAT",
        "ISTAT",
        "ISTAT",
        "ITIME",
        "ITIME",
        "ISTOP",
    ]
    assert report["tx_status"] == HOME
    assert report["error"] and not report["times"] and not report["trigger_verified"]
    assert report["failed_times"] == [
        "@ITIME 1 0 R 0 0 0 0 120 1",
        "@ITIME 1 1 A 0 1 51120 51124 51971 1",
    ]
    for rx in (a, b):
        assert rx.calls.count("IARM") == 1
        assert report["receivers"][rx.mac]["raw"] == rx.raw


@pytest.mark.parametrize(
    "following",
    [
        ISOLATED,
        "@ISTAT 1 done 6 6 6 - home",
        "@ISTAT 1 active 2 2 6 - held",
        HOME.replace("TIMEOUT", "LATE_ACK"),
        HOME.replace("2 2", "3 3"),
        HOME.replace("2 2", "2 1"),
        HOME.replace("ISTAT 1", "ISTAT 2"),
        "unrelated private reply",
    ],
)
def test_failed_round_cannot_change_identity_or_be_revived(following):
    tx, report = Mock(), {"times": []}
    tx.line.side_effect = [HELD, following]
    with pytest.raises(ValueError):
        bench._timing(tx, 1, bench._schedule((2000, 4500)), report)
    assert report == {
        "times": [],
        "tx_status": ISOLATED if following == ISOLATED else HELD,
    }
    assert [c.args[0] for c in tx.send.call_args_list] == ["ISTAT", "ISTAT"]


@pytest.mark.parametrize("late_home", [False, True])
def test_failed_poll_never_restarts_budget(monkeypatch, late_home):
    now = 0.0

    def advance(dt):
        nonlocal now
        now += dt

    def read(seconds):
        assert 0 < seconds <= min(1.0, 2 - now)
        if late_home and now > 1.5:
            advance(seconds + 0.001)
            return HOME
        return HELD

    monkeypatch.setattr(bench, "monotonic", lambda: now)
    monkeypatch.setattr(bench, "sleep", advance)
    tx, report = Mock(), {"times": []}
    tx.line.side_effect = read
    with pytest.raises(TimeoutError):
        bench._timing(tx, 1, bench._schedule((2000, 4500)), report)
    assert 2 <= now <= 2.002
    assert report == {"times": [], "tx_status": HELD}
    assert 1 < tx.send.call_count <= 101
    assert all(c.args == ("ISTAT",) for c in tx.send.call_args_list)


def test_abort_when_authority_lost_before_go():
    boards = [Board(i) for i in range(3)]
    outcome = execute(boards, lambda: "IARM" not in boards[2].calls)
    assert "IGO" not in boards[0].calls and not outcome["sent"]
    assert "ISTOP" in boards[0].calls


@pytest.mark.parametrize("cause", ["error", "buffered"])
def test_abort_when_receiver_stops_before_go(cause, monkeypatch):
    tx, a, b = Board(0), Board(1), Board(2)
    if cause == "buffered":
        a.in_waiting = 1
    else:
        # Force the USB error to surface before the second IARM completes.
        original = bench._receiver
        finished = Event()

        def reader(*args):
            original(*args)
            finished.set()

        monkeypatch.setattr(bench, "_receiver", reader)
        a.error = "early"
        write = b.write

        def wait_for_error(raw):
            if raw.startswith(b"IARM "):
                assert finished.wait(1)
            return write(raw)

        monkeypatch.setattr(b, "write", wait_for_error)
    result = execute([tx, a, b])
    assert not result["sent"] and not result["trigger_verified"]
    assert "IGO" not in tx.calls and tx.calls.count("ISTOP") == 1


def test_requires_distinct_boards_current_boot_and_timely_slots():
    tx, rx = Board(0), Board(1)
    with pytest.raises(ValueError):
        execute([tx, rx, rx])
    with pytest.raises(ValueError):
        execute([tx, rx], times=(2500, 3000))
    with pytest.raises(PermissionError):
        execute([tx, rx], lambda: False)
    rx.ep = replace(rx.ep, identity=replace(rx.initial, boot="0" * 16))
    with pytest.raises(ValueError):
        execute([tx, rx])
    assert "IPREP" not in tx.calls
