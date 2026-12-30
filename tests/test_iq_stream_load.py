"""Host-only ESR2 forwarding and loss accounting. No live ports or NICs."""

import json
import threading
import time
from types import SimpleNamespace

import pytest
from test_iq_stream import LinkDouble, frame

from csi_lab.hardware import iq_stream_bench as bench
from csi_lab.hardware import iq_stream_net as net
from csi_lab.hardware.iq_stream import PAIRS, PAYLOAD
from csi_lab.hardware.iq_stream_bench import _BoundedStream
from tools.acceptance import iq_stream_load as load
from tools.acceptance.iq_stream import verify


class Source:
    """A connected socket double. Raising timeout flushes a short batch."""

    def __init__(self, frames, *, fault=False):
        self.frames = iter(frames)
        self.end = threading.Event()
        self.fault = fault

    def getsockopt(self, *_):
        return 262144

    def recvfrom(self, *_):
        raise AssertionError("the kernel-filtered path should use recv()")

    def recv(self, n):
        data = next(self.frames, None)
        if data is None:
            self.end.set()
            if self.fault:
                raise OSError("isolated socket")
            time.sleep(0.002)
            raise TimeoutError
        if data == "idle":
            raise TimeoutError
        return data


@pytest.mark.parametrize("mode", ["python", "auto"])
def test_only_ephemeral_loopback_and_cleanup_on_send_error(monkeypatch, mode):
    opened = []

    class Loop:
        def __init__(self, family, kind):
            assert (family, kind) == (2, 3)
            self.closed = False
            self.port = 41000 + len(opened)
            opened.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.closed = True

        def bind(self, address):
            assert address == ("127.0.0.1", 0)

        def getsockname(self):
            return "127.0.0.1", self.port

        def connect(self, address):
            assert address == ("127.0.0.1", 41001 if self.port == 41000 else 41000)

        def setsockopt(self, *_):
            pass

        def settimeout(self, timeout):
            assert 0 < timeout <= 0.25

        def send(self, data):
            assert self.port == 41001 and data.startswith(b"ESR2")
            raise OSError

    monkeypatch.setattr(
        load,
        "socket",
        SimpleNamespace(
            socket=Loop, AF_INET=2, SOCK_DGRAM=3, SOL_SOCKET=1, SO_RCVBUF=5
        ),
    )
    with pytest.raises(OSError):
        load.loopback(mode)
    assert len(opened) == 2 and all(s.closed for s in opened)
    with pytest.raises(SystemExit):
        load.main(["--loopback", mode, "--speed", "2"])
    assert len(opened) == 2


@pytest.mark.parametrize("actual", [50, 0, 250, None])
def test_native_timeout_requires_exact_readback(monkeypatch, actual):
    calls = []

    class Fake:
        def setsockopt(self, level, kind, ms):
            assert (level, kind, ms) == (1, 2, 50)

        def getsockopt(self, level, kind):
            if actual is None:
                raise OSError
            return actual

        def setblocking(self, flag):
            calls.append(("native", flag))

        def settimeout(self, seconds):
            calls.append(("fallback", seconds))

    monkeypatch.setattr(bench, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        bench, "socket", SimpleNamespace(socket=Fake, SOL_SOCKET=1, SO_RCVTIMEO=2)
    )
    mode = bench._receive_timeout(Fake())
    if actual == 50:
        assert mode == "winsock_rcvtimeo" and calls == [("native", True)]
    else:
        assert mode == "python_timeout" and calls == [("fallback", 0.05)]


def test_pre_end_idle_must_not_signal_drain(tmp_path):
    folder = tmp_path / "tail"
    stream = _BoundedStream(folder, 7, max_bytes=PAYLOAD, order="IQ")
    started = threading.Event()
    source = Source([frame(0)])
    read = source.recv

    def recv(size):
        if not started.is_set():
            started.set()
            pipe.terminal.wait(1)
            raise TimeoutError
        return read(size)

    source.recv = recv
    pipe = net._Pipeline(source, None, stream, connected=True)
    pipe.note_start()
    pipe.writer.start()
    pipe.receiver.start()
    try:
        assert started.wait(1)
        pipe.drain(1)
        assert source.end.is_set()
    finally:
        pipe.close()
        stream.finish(expected_end=PAIRS)
    assert verify(folder)["complete"]
    assert pipe.stats["received_at_end"] == 0
    assert pipe.stats["received_after_end"] == 1
    assert pipe.stats["drain_complete"] and pipe.stats["drain_idle_us"] >= 0
    assert pipe.stats["start_to_first_us"] >= 0


def test_no_data_abort_never_waits_for_faulty_driver_or_fabricates_a_packet(tmp_path):
    entered, closed = threading.Event(), threading.Event()

    class Stuck:
        def recv(self, size):
            entered.set()
            if not closed.wait(3):
                raise OSError("would hang")
            return b""

        def shutdown(self, how):
            raise OSError

        def close(self):
            closed.set()

    folder = tmp_path / "blocked-read"
    stream = _BoundedStream(folder, 7, max_bytes=PAYLOAD, order="IQ")
    pipe = net._Pipeline(Stuck(), None, stream, connected=True)
    pipe.writer.start()
    pipe.receiver.start()
    assert entered.wait(1)
    pipe.drain(0.01)
    pipe.close()
    assert closed.is_set() and pipe.fault.is_set() and not pipe.drained.is_set()
    assert "drain" in pipe.errors and "shutdown" in pipe.errors
    assert pipe.stats["drain_complete"] is False
    assert pipe.stats["start_to_first_us"] is pipe.stats["drain_idle_us"] is None
    assert not pipe.receiver.is_alive() and not pipe.writer.is_alive()
    stream.finish(error="stuck", evidence={"host": pipe.stats})
    report = load.audit(folder)
    assert not report["complete"] and report["host"]["received_packets"] == 0
    assert report["host"]["socket_buffer_bytes"] is None
    assert report["host"]["payload_MB_s"] is None


def _run(root, frames, count, *, fault=False, defer=False):
    stream = _BoundedStream(root, 7, max_bytes=count * PAYLOAD, order="QI")
    source = Source(frames, fault=fault)
    pipe = net._Pipeline(source, None, stream, connected=True, requested_buffer=2**26)
    if not defer:
        pipe.writer.start()
    pipe.receiver.start()
    try:
        assert source.end.wait(1) or pipe.fault.is_set()
        pipe.drain(1)
    finally:
        if defer:
            pipe.writer.start()
        pipe.close()
    data = stream.finish(
        expected_end=count * PAIRS,
        error=" / ".join(pipe.errors.values()),
        evidence={"host": pipe.stats, "faults": pipe.errors},
    )
    assert verify(root) == data
    return load.audit(root)


def test_whole_and_partial_batches_reordered_noise_and_duplicate(tmp_path):
    count = 2 * net.BATCH + 3
    frames = [frame(PAIRS), "idle", frame(0), frame(PAIRS), frame(0, epoch=5)]
    frames.extend(frame(n * PAIRS) for n in range(2, count))
    result = _run(tmp_path / "spool", frames, count)
    assert result["complete"] and result["stored_packets"] == count
    assert result["reordered"] == result["duplicates"] == result["other_epoch"] == 1
    host = result["host"]
    assert (
        host["requested_buffer_bytes"] == 2**26
        and host["socket_buffer_bytes"] == 262144
    )
    assert (
        host["processed_packets"]
        == host["enqueued_packets"]
        == host["received_packets"]
        == count + 2
    )
    assert host["batches"] == 4 and 32 <= host["queue_peak_packets"] <= count + 2
    assert host["overflow_packets"] == host["unprocessed_packets"] == 0
    assert (
        host["processing_span_us"]
        >= host["receive_span_us"]
        >= host["max_receive_gap_us"]
    )
    assert host["payload_MB_s"] > 0


def test_disconnect_flushes_residual_batch_and_marks_error(tmp_path):
    result = _run(tmp_path / "cut", [frame(0), frame(PAIRS)], 2, fault=True)
    assert result["stored_packets"] == result["host"]["received_packets"] == 2
    assert not result["complete"] and result["failed"] and not result["gaps"]


def test_writer_fault_stops_queue_without_counting_bad_packet(tmp_path):
    packets = [frame(0), frame(PAIRS + 3), frame(2 * PAIRS)]
    result = _run(tmp_path / "bad", packets, 3)
    host = result["host"]
    assert host["processed_packets"] == 1 and host["unprocessed_packets"] == 2
    assert result["failed"] and result["stored_packets"] == 1
    assert not result["complete"] and host["payload_MB_s"] is None


def test_pending_reordered_packet_is_not_counted_as_written_after_fault(tmp_path):
    root = tmp_path / "held"
    result = _run(root, [frame(PAIRS), frame(PAIRS + 3), frame(2 * PAIRS)], 3)
    stats = verify(root)["evidence"]["host"]
    assert stats["processed_packets"] == 1 and stats["unprocessed_packets"] == 2
    assert (
        stats["reorder_pending_before_finish"]
        == stats["reorder_abandoned_packets"]
        == 1
    )
    assert not stats["drain_complete"]
    assert result["failed"] and result["stored_packets"] == 0
    assert result["missing_pairs"] == 3 * PAIRS


@pytest.mark.parametrize("worker", ["udp", "archive"])
def test_unexpected_worker_error_finalizes_as_failed(tmp_path, worker):
    root = tmp_path / worker
    stream = _BoundedStream(root, 7, max_bytes=PAYLOAD, order="IQ")
    source = Source([frame(0)])
    read = source.recv

    def recv(size):
        if source.end.is_set():
            raise TypeError("private source")
        source.end.set()
        return read(size)

    def feed(data):
        raise TypeError("private archive")

    if worker == "udp":
        source.recv = recv
    else:
        stream.feed = feed
    pipe = net._Pipeline(source, None, stream, connected=True)
    pipe.writer.start()
    pipe.receiver.start()
    try:
        assert pipe.fault.wait(1)
        pipe.drain(1)
    finally:
        pipe.close()
        stream.finish(
            expected_end=PAIRS,
            error=" / ".join(pipe.errors.values()),
            evidence={"host": pipe.stats, "faults": pipe.errors},
        )
    assert not pipe.receiver.is_alive() and not pipe.writer.is_alive()
    result = verify(root)
    assert not result["complete"] and "private" not in result["error"]
    assert "TypeError" in result["evidence"]["faults"][worker]
    stats = result["evidence"]["host"]
    assert not stats["drain_complete"] and stats["received_packets"] == 1
    assert stats["processed_packets"] == int(worker == "udp")
    assert stats["unprocessed_packets"] == int(worker == "archive")
    assert load.audit(root)["failed"]


def test_unexpected_legacy_stop_exception_preserves_start_error(tmp_path):
    link = LinkDouble()
    link.fail = "start"
    request = link.request

    def stop_failure(*args, **kwargs):
        if kwargs["op"] == "stop":
            raise TypeError("private control")
        return request(*args, **kwargs)

    link.request = stop_failure
    root = tmp_path / "legacy"
    with pytest.raises(TimeoutError, match="start lost"):
        link.run(root)
    result = verify(root)
    assert "start lost" in result["error"] and "private" not in result["error"]
    assert not result["evidence"]["stop_confirmed"]
    assert "TypeError" in result["evidence"]["faults"]["stop"]


def test_strict_queue_limit_with_stalled_writer_and_partial_batch(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(net, "QUEUE_PACKETS", net.BATCH + 2)
    count = net.BATCH * 2
    data = [frame(n * PAIRS) for n in range(count)]
    result = _run(tmp_path / "blocked", data, count, defer=True)
    host = result["host"]
    assert result["failed"] and not result["complete"] and host["host_overflows"] == 1
    assert host["received_packets"] == count
    assert host["queue_peak_packets"] == host["enqueued_packets"] == net.BATCH + 2
    assert host["overflow_packets"] == net.BATCH - 2
    assert (
        host["unprocessed_packets"] == 0
        and result["missing_pairs"] == (net.BATCH - 2) * PAIRS
    )


def test_explicit_stress_fails_on_overflow_only_emitted_bytes_count(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(net, "QUEUE_PACKETS", 1)
    monkeypatch.setattr(load.tempfile, "tempdir", str(tmp_path))
    assert load.main(["--simulate", "1", "--speed", "2"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["simulated"] and result["host"]["host_overflows"] == 1
    assert result["load"]["emitted_packets"] == net.BATCH
    assert result["missing_pairs"] == (net.BATCH - 1) * PAIRS
    assert (
        result["load"]["not_emitted_packets"]
        == result["load"]["target_packets"] - net.BATCH
    )
    assert not list(tmp_path.iterdir())


def _legacy(folder):
    stream = _BoundedStream(folder, 7, max_bytes=6 * PAYLOAD, order="IQ")
    for i in (0, 1, 4, 5):
        stream.feed(frame(i * PAIRS))
    source = {
        "host": {"foreign_packets": 0, "host_overflows": 0},
        "device": {"mac": "private"},
        "terminal": {"status": "OK", "produced": 6 * PAIRS, "sent": 6},
        "stop_confirmed": True,
    }
    stream.finish(expected_end=6 * PAIRS, evidence=source)


def test_independent_adapter_reconciliation_preserves_legacy_unknowns(tmp_path, capsys):
    folder = tmp_path / "evidence"
    _legacy(folder)
    original = {f: f.read_bytes() for f in folder.iterdir()}
    assert (
        load.main(
            [
                "--audit",
                str(folder),
                "--nic-before",
                "12",
                "1",
                "0",
                "--nic-after",
                "16",
                "3",
                "0",
            ]
        )
        == 0
    )
    result = capsys.readouterr().out
    assert str(tmp_path) not in result and "private" not in result
    report = json.loads(result)
    assert report["gap_details"] == [
        {
            "first_pair": 2 * PAIRS,
            "end_pair": 4 * PAIRS,
            "first_us": 67.2,
            "duration_us": 67.2,
            "packets": 2,
        }
    ]
    assert report["nic"] == {
        "unicast": 4,
        "discarded": 2,
        "errors": 0,
        "sent_minus_unicast_and_discarded": 0,
        "unicast_minus_received": None,
        "unicast_minus_stored": 0,
        "discarded_minus_missing": 0,
    }
    assert not report["complete"]
    assert original == {f: f.read_bytes() for f in folder.iterdir()}
    with pytest.raises(ValueError):
        load.audit(folder, nic_before=[2, 0, 0], nic_after=[1, 1, 0])
    with pytest.raises(SystemExit):
        load.main(["--audit", str(folder), "--nic-before", "1", "2", "3"])


def test_accounting_disallows_counter_and_terminal_substitution(tmp_path):
    folder = tmp_path / "tamper"
    _run(folder, [frame(0), frame(PAIRS)], 2)
    path = folder / "status.json"
    result = json.loads(path.read_bytes())
    for k, v in [
        ("received_packets", 3),
        ("batch_packets", 0),
        ("queue_peak_packets", 13),
        ("batches", 0),
        ("overflow_packets", True),
        ("schema", "unknown"),
    ]:
        host = result["evidence"]["host"]
        prior = host[k]
        host[k] = v
        path.write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(ValueError):
            load.audit(folder)
        host[k] = prior
    result["evidence"].update(
        terminal={"status": "OK", "produced": 3 * PAIRS, "sent": 3}, stop_confirmed=True
    )
    path.write_text(json.dumps(result), encoding="utf-8")
    with pytest.raises(ValueError):
        load.audit(folder)


def test_no_tail_inference_without_terminal_and_simulated_nic_refused(tmp_path):
    folder = tmp_path / "unknown"
    stream = _BoundedStream(folder, 7, max_bytes=3 * PAYLOAD, order="IQ")
    stream.feed(frame(PAIRS))
    stream.finish(evidence={})
    result = load.audit(folder, nic_before=[0, 0, 0], nic_after=[1, 1, 0])
    assert result["nic"]["discarded_minus_missing"] is None and not result["end_known"]
    assert result["host"] is None and not result["complete"]
    with pytest.raises(SystemExit):
        load.main(["--simulate", "1", "--nic-before", "0", "0", "0"])
