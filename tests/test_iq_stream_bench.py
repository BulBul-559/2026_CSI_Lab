"""No real UART, socket, board, or IDF. Exercise the isolated stream pair."""

import json
import threading
import time
from types import SimpleNamespace

import pytest
from test_iq_capture import lab as lab_fixture
from test_iq_stream import frame
from test_iq_wired_bench import manifest

from csi_lab.hardware import iq_stream_bench as bench
from csi_lab.hardware.iq_mode import ModeInfo
from csi_lab.hardware.iq_stream import PAIRS, RATE
from tools.acceptance import iq_stream_bench as cli
from tools.acceptance.iq_build import OUT, restore
from tools.acceptance.iq_dual_build import MODE, STREAM_MARKERS
from tools.acceptance.iq_overlay import ROOTS, apply_iq_overlay
from tools.acceptance.iq_stream import verify
from tools.acceptance.iq_stream_overlay import apply_stream_overlay
from tools.acceptance.iq_wired import dual_plan

lab = lab_fixture
NIC = "020000001123"
INFO = ModeInfo("010203040506", "a" * 16, "iq", "b" * 64, "c" * 64, "valid", True, None)
IDENTITY = f"@MODE 1 {INFO.mac} {INFO.boot} iq {INFO.running_elf} {INFO.other_elf} valid 1 -\n".encode()
PACKETS = RATE // PAIRS
TARGET = PACKETS * PAIRS


class Rig:
    """Model the UART watchdog and a separate fixed-peer datagram source."""

    def __init__(self):
        self.commands = []
        self.replies = []
        self.identity = IDENTITY
        self.speed = 1000
        self.started = threading.Event()
        self.done = threading.Event()
        self.permit = True
        self.lost_ack = False
        self.full = False
        self.pos = 0
        self.receipt = f"@ESR2 1 END 00000007 OK {TARGET} {PACKETS} 999999 2\n".encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def setsockopt(self, *_):
        pass

    def settimeout(self, _):
        pass

    def bind(self, endpoint):
        assert endpoint == ("169.254.195.89", 55031)

    def connect(self, endpoint):
        assert endpoint == ("169.254.195.90", 55031)

    def recvfrom(self, _):
        if not self.started.wait(0.01) or self.done.is_set():
            time.sleep(0.002)
            raise TimeoutError
        i = self.pos
        self.pos += 1
        if self.pos == (PACKETS if self.full else 3):
            self.done.set()
        if self.full and i % 160 == 0:
            time.sleep(0.001)
        return frame((i if self.full else (0, 2, 2)[i]) * PAIRS), (
            bench.BOARD,
            bench.PORT,
        )

    def write(self, line):
        cmd = line.strip().decode()
        self.commands.append(cmd)
        if cmd == "MINFO":
            self.replies.append(self.identity)
        elif cmd == "STINFO":
            self.replies.append(
                f"@ESR2 1 READY 00000007 {self.speed} 2462000000 20000000 10\n".encode()
            )
        elif cmd == f"STSTART 00000007 {NIC} 1":
            self.started.set()
            self.replies.append(
                b"" if self.lost_ack else f"@ESR2 1 START 00000007 {TARGET}\n".encode()
            )
        elif cmd == "STSTOP 00000007":
            self.replies.append(b"@ESR2 1 END 00000007 CANCELLED 2016 3 200000 1\n")
        else:
            assert cmd == "STKEEP 00000007"
        return len(line)

    def readline(self, _):
        if self.replies:
            return self.replies.pop(0)
        if self.done.wait(0.03):
            return self.receipt
        return b""

    def run(self, folder):
        return bench.capture(
            self,
            INFO,
            folder,
            peer=NIC,
            seconds=1,
            order="IQ",
            allowed=lambda: self.permit,
            socket_factory=lambda *_: self,
        )


def test_bounded_receive_and_end_readback(tmp_path, monkeypatch):
    rig = Rig()
    rig.full = True
    # Use the simulated sample clock for the UART timeout. A loaded CI host
    # need not maintain the real board's 40 MB/s to exercise protocol logic.
    monkeypatch.setattr(
        bench,
        "time",
        SimpleNamespace(monotonic=lambda: rig.pos / PACKETS, sleep=time.sleep),
    )
    stream = tmp_path / "stream"
    data = rig.run(stream)
    assert data == verify(stream)
    assert data["complete"] and data["end_known"] and data["recorded_pairs"] == TARGET
    assert rig.commands.count("STKEEP 00000007") >= 1
    assert rig.commands[-1] == "MINFO"


def test_missing_tail_is_explicit_not_padded(tmp_path):
    port = Rig()
    folder = tmp_path / "drop"
    data = port.run(folder)
    assert port.commands.count("STINFO") == 11
    assert verify(folder) == data
    assert data["end_known"] and not data["complete"]
    assert data["duplicates"] == 1 and data["missing_pairs"] == TARGET - 2 * PAIRS
    assert data["gaps"] == 2 and (folder / "samples.iq8").stat().st_size == 4 * PAIRS
    assert data["evidence"]["stop_confirmed"]
    assert not data["evidence"]["stop_requested"]
    host = data["evidence"]["host"]
    assert host["start_to_first_us"] >= 0
    assert host["received_at_end"] + host["received_after_end"] == 3
    assert host["drain_complete"] and host["drain_idle_us"] >= 0
    assert host["reorder_pending_before_finish"] == 1
    assert host["reorder_abandoned_packets"] == 0


def test_end_receipt_does_not_cut_off_buffered_datagrams(tmp_path, monkeypatch):
    rig = Rig()
    original = rig.recvfrom
    delayed = False

    def recv(size):
        nonlocal delayed
        if rig.done.is_set() and not delayed:
            delayed = True
            time.sleep(0.22)  # Beyond the old 150 ms cutoff
            return frame((PACKETS - 1) * PAIRS), (bench.BOARD, bench.PORT)
        return original(size)

    monkeypatch.setattr(rig, "recvfrom", recv)
    data = rig.run(tmp_path / "delayed")
    assert delayed and data["recorded_pairs"] == PAIRS * 3
    assert not data["complete"] and data["missing_pairs"] == TARGET - 3 * PAIRS


def test_lost_ack_stops_once_without_retry(tmp_path):
    port = Rig()
    port.lost_ack = True
    folder = tmp_path / "lost"
    with pytest.raises(ValueError, match="启动回执"):
        port.run(folder)
    data = verify(folder)
    assert (
        "error" in data
        and not data["end_known"]
        and not data["evidence"]["stop_confirmed"]
    )
    assert port.commands[-1] == "STSTOP 00000007"
    assert sum(s.startswith("STSTART ") for s in port.commands) == 1


@pytest.mark.parametrize(
    "fault", ["wrong_nonce", "timeout", "short_write", "lost_start"]
)
def test_no_duplicate_stop_or_hidden_control_failure(tmp_path, monkeypatch, fault):
    rig = Rig()
    rig.lost_ack = fault == "lost_start"
    write = rig.write
    folder = tmp_path / fault
    # Advance only the control clock. Neither the PHY nor a real UART is used.
    ticks = iter(n / 10 for n in range(100))
    monkeypatch.setattr(
        bench,
        "time",
        SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None),
    )

    def write_fault(line):
        size = write(line)
        if line.startswith(b"STSTART "):
            rig.permit = False
        if line.startswith(b"STSTOP "):
            if fault == "lost_start":
                raise RuntimeError("unexpected write failure")
            if fault == "short_write":
                return size - 1
            if fault == "timeout":
                rig.readline = lambda _: b""
            else:
                rig.replies[-1] = rig.replies[-1].replace(b"00000007", b"00000008")
        return size

    rig.write = write_fault
    exc_type, reason = {
        "wrong_nonce": (ValueError, "终止回执"),
        "timeout": (TimeoutError, "终止回执超时"),
        "short_write": (OSError, "未完整发出"),
        "lost_start": (ValueError, "启动回执"),
    }[fault]
    with pytest.raises(exc_type, match=reason):
        rig.run(folder)
    result = verify(folder)
    evidence = result["evidence"]
    assert rig.commands.count("STSTOP 00000007") == 1
    assert sum(s.startswith("STSTART ") for s in rig.commands) == 1
    assert "error" in result and not result["complete"] and not result["end_known"]
    assert evidence["stop_requested"] and not evidence["stop_confirmed"]
    assert reason in evidence["faults"]["control"]
    assert "未确认板端停止" in evidence["faults"]["stop"]
    assert evidence["host"]["drain_complete"] is None
    assert evidence["host"]["received_at_end"] is None
    assert evidence["host"]["received_after_end"] is None


@pytest.mark.parametrize("case", ["cancel", "crossed_ok", "noise", "wrong_epoch"])
def test_uart_diagnostic_stops_once_and_keeps_failure(tmp_path, case):
    rig = Rig()
    folder = tmp_path / case
    normal = rig.receipt
    rig.receipt = b"E (5000) task_wdt: PRIVATE-DETAIL\r\n"
    write = rig.write

    def output(line):
        size = write(line)
        if line.startswith(b"STSTOP "):
            if case == "noise":
                rig.replies.clear()
            elif case == "wrong_epoch":
                rig.replies[-1] = normal.replace(b"00000007", b"deadbeef")
            elif case == "crossed_ok":
                rig.replies[-1] = normal
        return size

    rig.write = output
    if case in ("noise", "wrong_epoch"):
        with pytest.raises(ValueError, match="终止回执"):
            rig.run(folder)
    else:
        rig.run(folder)
    result = verify(folder)
    evidence = result["evidence"]
    assert not result["complete"] and "error" in result
    assert result["end_known"] is (case == "crossed_ok")
    assert evidence["stop_confirmed"] is (case in ("cancel", "crossed_ok"))
    assert evidence["stop_requested"] and "control" in evidence["faults"]
    assert rig.commands.count("STSTOP 00000007") == 1
    assert sum(c.startswith("STSTART") for c in rig.commands) == 1
    diag = evidence["unexpected_uart"]
    assert diag["task_wdt_text"] and diag["first_us"] >= 0
    assert diag["reads"] == (16 if case == "noise" else 1)
    assert "PRIVATE-DETAIL" not in json.dumps(result)
    assert diag["idle_timeout_mask"] == 0 and not diag["watchdog_trigger_text"]


def test_uart_watchdog_evidence_separates_idle_and_current_task(tmp_path):
    rig = Rig()
    rig.receipt = b"E task_wdt: Task watchdog got triggered. PRIVATE\r\n"
    write = rig.write

    def stop_with_diagnostics(line):
        n = write(line)
        if line.startswith(b"STSTOP "):
            rig.replies[:0] = [
                b"E task_wdt:  - IDLE0 (CPU 0)\r\n",
                b"E task_wdt: CPU 0: st_net\r\n",
                b"E task_wdt: CPU 1: snapshot\r\n",
                b"other:  - IDLE1 (CPU 1)\r\n",
            ]
        return n

    rig.write = stop_with_diagnostics
    rig.run(tmp_path / "wdt")
    result = verify(tmp_path / "wdt")
    diag = result["evidence"]["unexpected_uart"]
    assert diag["reads"] == 5 and diag["watchdog_trigger_text"]
    assert diag["idle_timeout_mask"] == 1 and diag["sender_on_cpu0"]
    assert diag["capture_on_cpu1"] and "PRIVATE" not in json.dumps(result)
    assert not result["complete"] and result["evidence"]["stop_confirmed"]
    assert rig.commands.count("STSTOP 00000007") == 1


def test_unknown_lease_and_declined_profiles(tmp_path):
    for change in [
        {"permit": False},
        {"speed": 100},
        {"identity": IDENTITY.replace(b"iq", b"csi")},
    ]:
        port = Rig()
        vars(port).update(change)
        with pytest.raises((PermissionError, ValueError)):
            port.run(tmp_path / "refused")
        assert not port.started.is_set()
    for mac, seconds, order in [
        (NIC, 11, "IQ"),
        (NIC, 0, "IQ"),
        ("ff0000000000", 1, "IQ"),
        (NIC, 2, None),
        ("000000000000", 1, "QI"),
    ]:
        with pytest.raises(ValueError):
            bench.check_options(mac, seconds, order)


def test_cancel_after_start(tmp_path):
    port = Rig()
    data = bench.capture(
        port,
        INFO,
        tmp_path / "cancel",
        peer=NIC,
        seconds=1,
        order="QI",
        allowed=lambda: not port.started.is_set(),
        socket_factory=lambda *_: port,
    )
    assert not data["complete"] and not data["end_known"] and "error" in data
    assert data["evidence"]["terminal"]["status"] == "CANCELLED"
    assert data["evidence"]["stop_requested"] and data["evidence"]["stop_confirmed"]
    assert port.commands[-2:] == ["STSTOP 00000007", "MINFO"]


@pytest.mark.parametrize(
    "mutation", ["epoch", "length", "elapsed", "backlog", "active", "drain"]
)
def test_invalid_terminal_cannot_certify(mutation):
    record = Rig().receipt.split()
    field, value = {
        "epoch": (3, b"deadbeef"),
        "active": (4, b"RUNNING"),
        "drain": (4, b"DRAIN"),
        "length": (5, b"12"),
        "elapsed": (7, b"1"),
        "backlog": (8, b"8"),
    }[mutation]
    record[field] = value
    with pytest.raises(ValueError):
        bench._terminal(b" ".join(record) + b"\n", "00000007", TARGET)


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
@pytest.mark.parametrize("refused", [True, False])
def test_explicit_pair_only_and_single_recovery(lab, tmp_path, monkeypatch, refused):
    local = lab.modes.transport
    path = manifest(lab, tmp_path)
    with pytest.raises(ValueError):
        dual_plan(local, lab.mac, tmp_path, stream_bench=True)
    pair = json.loads(path.read_bytes())
    pair["stream_bench"] = True
    pair["iq"]["commands"].extend(STREAM_MARKERS)
    path.write_text(json.dumps(pair))
    with pytest.raises(ValueError):
        dual_plan(local, lab.mac, tmp_path)
    bindings = tmp_path / "binding.json"
    bindings.write_text(
        json.dumps(
            {"schema_version": 1, "devices": [local.boards[lab.mac].model_dump()]}
        )
    )
    monkeypatch.setattr(cli, "LocalModes", lambda *_: local)
    calls = []
    partial = {
        "complete": False,
        "evidence": {"terminal": {"status": "OK"}, "stop_confirmed": True},
        "sha256": "b" * 64,
        "gaps": 1,
        "end_known": True,
    }

    def run_once(uart, observed, out, **options):
        assert observed.running == "iq" and observed.state == "valid"
        calls.append(observed)
        if refused:
            raise bench.LinkDeclined("not gigabit")
        return partial

    monkeypatch.setattr(cli, "capture", run_once)
    monkeypatch.setattr(cli, "verify", lambda out: partial.copy())
    args = [
        str(bindings),
        "--reports",
        str(tmp_path),
        "--mac",
        lab.mac,
        "--nic-mac",
        NIC,
        "--seconds",
        "10",
        "--order",
        "IQ",
    ]
    assert cli.main(args) == 0 and lab.opened == 0
    assert cli.main([*args, "--epoch", tmp_path.name, "--preflight"]) == 0
    assert lab.commands == ["MINFO"]
    out = tmp_path / "one"
    assert (
        cli.main(
            [
                *args,
                "--epoch",
                tmp_path.name,
                "--execute",
                lab.device.boot,
                "--out",
                str(out),
            ]
        )
        == 1
    )
    assert (
        len(calls) == 1
        and lab.device.running == "csi"
        and lab.commands.count("MCOMMIT") == 2
    )
    result = json.loads((out / "result.json").read_bytes())
    assert result["restored"] and not result["success"]
    if refused:
        assert result["stream"]["started"] is False


@pytest.mark.skipif(not (OUT / "sources.zip").is_file(), reason="IQ-100 封存包未找到")
def test_overlay_keeps_short_commands_and_phy_only(tmp_path):
    tree = tmp_path / "tree"
    restore(OUT / "sources.zip", tree)
    with pytest.raises(ValueError):
        apply_stream_overlay(tree)
    apply_iq_overlay(tree, "s31", MODE)
    apply_stream_overlay(tree)
    main = tree / ROOTS["s31"] / "main"
    src = (main / "snapshot.c").read_text()
    assert src.index("if (lab_mode_command") < src.index("if (stream_command")
    assert "REC 179456 1" in src and "REC 8257536 1" in src
    assert "else st_publish();" in src
    phy = (main / "s31_phy.inc").read_text()
    assert "esp_eth_driver_install" in phy and "socket" not in phy and "KEY" not in phy
    with pytest.raises(FileExistsError):
        apply_stream_overlay(tree)
