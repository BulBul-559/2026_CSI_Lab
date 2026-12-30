"""Read-only verification of ESR2 benchmark evidence and compact indexed streams."""

import hashlib
import json
import math

from .iq_stream import CENTER, PAIRS, RATE, TERMINAL_STATUSES

PREVIEW_PAIRS = 179_456
MAX_GAP_DETAILS = 24
BLOCK_BYTES = 1024 * 1024


def _check(condition):
    if not condition:
        raise ValueError("ESR2 统计、时基或索引不一致")


def _count(data, key):
    value = data.get(key) if isinstance(data, dict) else None
    _check(type(value) is int and 0 <= value < 2**53)
    return value


def _expect(data, **expected):
    for key, value in expected.items():
        _check(key in data and type(data[key]) is type(value) and data[key] == value)


def benchmark(raw):
    """Statistics only, as emitted by demo/esp_sdr/benchmark_s31_stream.py."""
    report = json.loads(raw)
    epoch = _count(report, "epoch")
    rate = _count(report, "sample_rate_sps")
    _check(epoch < 2**32 and rate in (RATE, 2 * RATE))
    _expect(report, frequency_hz=CENTER, bits_per_component=8, overlapping_packets=0)
    for name, transport, sequence in (
        ("start_status", "ethernet", epoch),
        ("stop_status", "idle", (epoch + 1) % 2**32),
    ):
        status = report.get(name)
        _check(isinstance(status, dict))
        _expect(
            status,
            product="ESP-SDR RX",
            protocol=2,
            transport=transport,
            frequency=CENTER,
            rate=rate,
            epoch=sequence,
        )

    unique = _count(report, "unique_packets")
    recorded = unique * PAIRS
    duplicates = _count(report, "duplicate_packets")
    reordered = _count(report, "out_of_order_arrivals")
    _expect(
        report, packets_received=unique + duplicates, received_iq_bytes=2 * recorded
    )
    first = _count(report, "first_sample")
    end = _count(report, "last_packet_first_sample") + PAIRS
    gaps = _count(report, "sample_gaps")
    missing = _count(report, "missing_sample_pairs_between_packets")
    longest = _count(report, "longest_contiguous_sample_pairs")
    start = _count(report, "longest_start_sample")
    seconds = report.get("longest_contiguous_seconds")
    _check(
        end < 2**53
        and end - first == recorded + missing
        and reordered < unique + duplicates
        and gaps < unique
        and gaps <= missing
        and bool(gaps) == bool(missing)
        and ("unaligned_gaps" not in report or _count(report, "unaligned_gaps") <= gaps)
        and first <= start <= end - longest
        and longest % PAIRS == 0
        and 0 < longest <= recorded - gaps * PAIRS
        and (gaps + 1) * longest >= recorded
        and type(seconds) in (float, int)
        and seconds < 2**53
        and math.isclose(seconds, longest / rate, rel_tol=1e-8)
    )
    drops = {
        key: _count(report.get("board_dropped_sample_pairs"), key)
        for key in ("capture_overruns", "ring_drops", "transport_drops")
    }
    return {
        "kind": "report",
        "epoch": epoch,
        "rate_hz": rate,
        "center_hz": CENTER,
        "first_sample": first,
        "start_known": first == 0,
        "end_known": False,
        "complete": False,
        "recorded_pairs": recorded,
        "gaps": gaps,
        "missing_pairs": missing,
        "duplicates": duplicates,
        "reordered": reordered,
        "longest_pairs": longest,
        "longest_start": start,
        "board_drops": drops,
    }


_TRANSPORT_COUNTS = (
    "received_packets",
    "enqueued_packets",
    "processed_packets",
    "queue_peak_packets",
    "queue_capacity_packets",
    "overflow_packets",
)


def host_statistics(host, summary):
    """Cross-check worker counters independently of board submissions and NIC stats."""
    if host is None:
        return None
    _check(isinstance(host, dict))
    legacy = ("host_overflows", "foreign_packets")
    if "schema" not in host:
        # Legacy recordings never measured the queue. Do not let removal of
        # the schema turn unsupported worker counters into legacy evidence.
        _check(not any(k in host for k in _TRANSPORT_COUNTS))
        result = {k: _count(host, k) for k in legacy if k in host}
        _check(not result.get("host_overflows") or summary["failed"])
        return result
    _check(host["schema"] == "esr2-host/1")
    result = {k: _count(host, k) for k in legacy}
    if "receive_wait" in host:
        _check(host["receive_wait"] in ("winsock_rcvtimeo", "python_timeout"))
        result["receive_wait"] = host["receive_wait"]
    for key in (
        *_TRANSPORT_COUNTS,
        "batch_packets",
        "batches",
        "aborted_packets",
        "unprocessed_packets",
        "peak_queue_wait_us",
        "peak_batch_process_us",
        "max_receive_gap_us",
    ):
        result[key] = _count(host, key)
    for key in (
        "requested_buffer_bytes",
        "socket_buffer_bytes",
        "receive_span_us",
        "processing_span_us",
    ):
        _check(key in host)
        result[key] = None if host[key] is None else _count(host, key)
    rx = result["received_packets"]
    queued = result["enqueued_packets"]
    fed = result["processed_packets"]
    lost = result["overflow_packets"]
    aborted = result["aborted_packets"]
    unprocessed = result["unprocessed_packets"]
    _check(
        result["batch_packets"] > 0
        and result["queue_capacity_packets"] > 0
        and rx == queued + lost + aborted
        and queued == fed + unprocessed
        and bool(lost) == bool(result["host_overflows"])
        and result["batches"] <= queued <= result["batches"] * result["batch_packets"]
        and result["queue_peak_packets"]
        <= min(result["queue_capacity_packets"], queued)
        and bool(queued) == bool(result["queue_peak_packets"])
        and (result["receive_span_us"] is not None) == bool(rx)
        and result["max_receive_gap_us"] <= (result["receive_span_us"] or 0)
        and (not (lost or unprocessed or aborted) or summary["failed"])
    )
    if not summary["failed"]:
        _check(
            fed
            == summary["recorded_pairs"] // PAIRS
            + sum(
                summary[k] for k in ("duplicates", "late", "other_epoch", "malformed")
            )
        )
    # Starts at first recv, ends after the last successful feed. Neither a
    # PHY rate nor a storage benchmark, and does not include the final fsync.
    span = result["processing_span_us"]
    result["payload_MB_s"] = (
        round(2 * summary["recorded_pairs"] / span, 3)
        if span and not unprocessed
        else None
    )
    return result


def _transport(evidence, summary):
    """Expose counts only. Never return raw host, device or error dictionaries."""
    host = host_statistics(evidence.get("host"), summary) or {}
    terminal = evidence.get("terminal", {})
    stored = summary["recorded_pairs"] // PAIRS
    if "processed_packets" in host:
        # A failed feed may have stored one packet just before it raised.
        writing_failed = "archive" in evidence.get("faults", {})
        _check(
            stored
            <= host["processed_packets"]
            + int(writing_failed and host["unprocessed_packets"] > 0)
        )
        if not summary["failed"]:
            source = evidence["host"]
            _check(source.get("drain_complete", True) is True)
            if "reorder_abandoned_packets" in source:
                _check(_count(source, "reorder_abandoned_packets") == 0)
    return {
        "target_packets": evidence["target"] // PAIRS,
        "submitted_packets": terminal.get("sent"),
        "stored_packets": stored,
        "terminal_status": terminal.get("status"),
        **{k: host.get(k) for k in _TRANSPORT_COUNTS},
    }


def _uart_receipt(evidence, *, expected, end, recorded, failed):
    """Validate the fixed UART/1 window independently of the spool flags."""
    _expect(evidence, protocol="S31-ESR2-UART/1")
    seconds = _count(evidence, "seconds")
    target = _count(evidence, "target")
    _check(1 <= seconds <= 10 and end <= target == seconds * RATE // PAIRS * PAIRS)
    faults = evidence.get("faults", {})
    _check(isinstance(faults, dict) and isinstance(evidence.get("host", {}), dict))
    _check(not faults or failed)
    # Older recordings have no STSTOP request flag. An END can arrive
    # independently, including after a host failure initiated a stop.
    if "stop_requested" in evidence:
        _check(type(evidence["stop_requested"]) is bool)
        _check(not evidence["stop_requested"] or failed)
    _expect(evidence, stop_confirmed="terminal" in evidence)
    if not evidence["stop_confirmed"]:
        _check(expected is None and failed)
        return

    terminal = evidence["terminal"]
    produced = _count(terminal, "produced")
    sent = _count(terminal, "sent")
    elapsed = _count(terminal, "elapsed_us")
    backlog = _count(terminal, "backlog")
    status = terminal.get("status")
    _check(isinstance(status, str) and status in TERMINAL_STATUSES)
    _check(elapsed < 10**8 and backlog < 10**6)
    _check(end <= produced <= target and produced % PAIRS == 0)
    _check(recorded <= sent * PAIRS <= produced)
    if status == "OK":
        _check(expected == produced == sent * PAIRS == target)
        _check(backlog < 7 and abs(elapsed - target // (RATE // 1_000_000)) <= 100000)
        _check("device" not in faults)
    else:
        # Partial counts locate the last possible received sample, but do
        # not certify an endpoint or justify adding an unobserved tail.
        _check(expected is None and failed)


def _timeline(lines, spans=None, *, fixed_packets, end_known):
    position = stored = longest = gaps = missing = offset = 0
    first = start = origin = previous = None
    details = []
    for line in lines:
        _check(len(line) <= 1024)
        item = json.loads(line)
        end = _count(item, "end_exclusive")
        kind = item.get("kind")
        _check(end > position and previous != kind)
        if fixed_packets:
            _check(end % PAIRS == 0)
        length = end - position
        if kind == "gap":
            _expect(item, first_missing=position)
            missing += length
            gaps += 1
            if gaps <= MAX_GAP_DETAILS:
                details.append([position, end])
        else:
            _check(kind == "segment" and length % PAIRS == 0)
            _expect(item, first_sample=position, byte_offset=2 * stored)
            clock = _count(item, "first_time_us") - position // (RATE // 1_000_000)
            if first is None:
                first, origin = position, clock
            _check(clock >= 0 and clock == origin)
            if length > longest:
                longest, offset, start = length, stored * 2, position
            if spans is not None:
                spans.append([position, end])
            stored += length
        previous, position = kind, end
    # A gap must be bounded by a later packet or a verified endpoint.
    _check(end_known or previous != "gap")
    return (
        {
            "recorded_pairs": stored,
            "missing_pairs": missing,
            "longest_pairs": longest,
            "first_sample": first,
            "gaps": gaps,
        },
        details,
        position,
        start,
        offset,
    )


class SpoolReader:
    """Rebuild the timeline before streaming over IQ8. Retain just one gap-free preview."""

    def __init__(self, report, lines, *, navigation=False):
        epoch = _count(report, "epoch")
        _check(epoch < 2**32 and report.get("order") in ("IQ", "QI"))
        expected = report.get("expected_end")
        evidence = report.get("evidence")
        _check(isinstance(evidence, dict))
        uart = "protocol" in evidence
        self._spans = [] if navigation else None
        fields, details, end, start, offset = _timeline(
            lines, self._spans, fixed_packets=uart, end_known=expected is not None
        )
        if navigation:
            self._end_pair = end
            self._blocks = []
            self._block = hashlib.sha256()
        if expected is not None:
            _check(_count(report, "expected_end") == end)
        counters = {
            k: _count(report, k)
            for k in ("duplicates", "reordered", "late", "other_epoch", "malformed")
        }
        starts = fields["first_sample"] == 0
        failed = "error" in report or "finalize_error" in report
        if uart:
            _uart_receipt(
                evidence,
                expected=expected,
                end=end,
                recorded=fields["recorded_pairs"],
                failed=failed,
            )
        complete = (
            starts
            and expected == fields["recorded_pairs"]
            and not failed
            and not (fields["gaps"] or counters["late"] or counters["malformed"])
        )
        flags = {
            "start_known": starts,
            "end_known": expected is not None,
            "complete": complete,
        }
        _expect(
            report,
            schema="esr2-spool/1",
            center_hz=CENTER,
            rate_hz=RATE,
            order_verified=False,
            **fields,
            **flags,
        )
        self.summary = dict(
            kind="spool",
            epoch=epoch,
            center_hz=CENTER,
            rate_hz=RATE,
            order=report["order"],
            longest_start=start,
            gap_ranges=details,
            failed=failed,
            simulated=evidence.get("simulated") is True,
            **fields,
            **flags,
            **counters,
        )
        if "board_drops" in evidence:
            self.summary["board_drops"] = {
                key: _count(evidence["board_drops"], key)
                for key in ("capture_overruns", "ring_drops", "transport_drops")
            }
        if evidence.get("stop_confirmed") is True:
            self.summary["stop_confirmed"] = True
        if uart:
            self.summary["transport"] = _transport(evidence, self.summary)
        self._expected = report.get("sha256")
        self._digest = hashlib.sha256()
        self._at = 0
        self.size = fields["recorded_pairs"] * 2
        self._left = offset
        self._right = offset + 2 * min(PREVIEW_PAIRS, fields["longest_pairs"])
        self.window = bytearray()

    def feed(self, chunk):
        end = self._at + len(chunk)
        if end > self.size:
            raise ValueError("ESR2 存在未索引的原始字节")
        self._digest.update(chunk)
        if self._spans is not None:
            # Blocks address the compact IQ8 file, not the absolute sample
            # timeline. Neither a gap nor an HTTP chunk resets the digest.
            view = memoryview(chunk)
            at = self._at
            while at < end:
                stop = min(end, at + BLOCK_BYTES - at % BLOCK_BYTES)
                self._block.update(view[at - self._at : stop - self._at])
                if stop % BLOCK_BYTES == 0:
                    self._blocks.append(self._block.hexdigest())
                    self._block = hashlib.sha256()
                at = stop
        if end > self._left and self._at < self._right:
            self.window.extend(
                chunk[max(0, self._left - self._at) : self._right - self._at]
            )
        self._at = end

    def finish(self):
        if self._at != self.size or self._digest.hexdigest() != self._expected:
            raise ValueError("ESR2 归档摘要或样本计数不符")
        if self._spans is not None:
            tail = [self._block.hexdigest()] if self.size % BLOCK_BYTES else []
            self.summary["navigation"] = {
                "spans": self._spans,
                "end_pair": self._end_pair,
                "block_bytes": BLOCK_BYTES,
                "sha256_blocks": self._blocks + tail,
            }
        return self.summary
