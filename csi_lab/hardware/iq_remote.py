"""C5 CH11 passive capture through a dedicated LM1 bridge.

The caller owns the serial interlock, mode transaction and durable store.
Never retries a state-changing command or frees data on failure.
"""

import hashlib
import re
from time import monotonic, sleep

from . import iq_air_window as window
from .iq_blocks import BlockAssembler, EndReceipt, Saved

READ_SECONDS = 50
STATUS_ATTEMPTS = 4


def _need(condition):
    if not condition:
        raise ValueError("无线快照身份、状态或完整性校验失败")


class FrozenSnapshot:
    def __init__(self, bridge, leaf, evidence, allowed, *, clock=monotonic, wait=sleep):
        self.bridge = bridge
        self.leaf = leaf
        self.evidence = evidence
        self.allowed = allowed
        self.clock = clock
        self.wait = wait
        self.started = clock()
        self.reader = None
        self.status = None
        self.digest = None
        self.receipt = None
        rnd = evidence["round_no"]
        _need(type(rnd) is int and 0 < rnd < 2**31)
        _need(re.fullmatch("[a-f0-9]{32}", evidence["run_id"]))
        _need(leaf.running == "iq" and leaf.idle and leaf.state == "valid")
        _need(bridge.identity.running == "csi" and bridge.identity.mac != leaf.mac)
        self.key = f"{leaf.boot} {rnd} {evidence['run_id']}"

    def check(self, margin=0):
        if not self.allowed() or self.clock() + margin >= self.started + READ_SECONDS:
            raise TimeoutError("快照读回授权已到期")

    def query(self, command, *, polling=False):
        # Only an explicit challenge miss permits a fresh read-only status.
        prefix = f"@WBR {self.leaf.mac} "
        for attempt in range(STATUS_ATTEMPTS if polling else 1):
            if attempt:
                self.wait(0.2)
            self.check(2.6)
            self.bridge.send(
                f"WBR {self.bridge.identity.boot} {self.leaf.mac} {command}"
            )
            line = self.bridge.line(2.6)
            self.check()
            if polling and line in ("@WERR CHALLENGE", "@WERR UNKNOWN"):
                continue
            _need(line.startswith(prefix))
            return line[len(prefix) :]
        raise TimeoutError("快照状态未确认")

    def read(self, segment_for_crc):
        r = self.evidence
        _need("requested" not in r)
        r.update(stage="snapshot", requested=True)
        key = self.key
        _need(self.query(f"WSNAP {key}") == f"@WSNAP 1 {key} ACCEPTED")
        r["accepted"] = True
        self.wait(1.0)
        r["stage"] = "status_before"
        self.status = self.query(f"WSTAT {key}", polling=True)
        if self.status == f"@WSTAT 1 {key} FAILED":
            r["capture_failed"] = True
            raise ValueError("板端未生成有效快照")
        match = re.fullmatch(
            rf"@WSTAT 1 {key} READY {window.SIZE} ([0-9a-f]{{8}}) ([0-9a-f]{{8}}) 1",
            self.status,
        )
        _need(match and match[1] == match[2])
        crc = match[1]
        r["status_before"] = {
            "bytes": window.SIZE,
            "crc32": crc,
            "recomputed_crc32": match[2],
            "signature": 1,
        }
        segment = segment_for_crc(crc)
        _need(segment.device == self.leaf.mac and segment.boot == self.leaf.boot)
        self.receipt = EndReceipt(segment.tag, segment.size, int(crc, 16))
        self.reader = BlockAssembler(segment)
        r["stage"] = "windows"
        transfer = r["transfer"] = {"segment_tag": segment.tag.hex()}
        window.download(
            segment,
            self.reader,
            query=self.query,
            read=self.bridge.wire.read,
            check=self.check,
            evidence=transfer,
            retry_noend=True,
        )
        r["stage"] = "integrity"
        raw = self.reader.verified(self.receipt)
        self.digest = hashlib.sha256(raw).hexdigest()
        return raw

    def verify_held(self):
        r = self.evidence
        _need(self.digest and not r.get("release_requested"))
        r["stage"] = "status_after"
        _need(self.query(f"WSTAT {self.key}", polling=True) == self.status)
        r["status_after"] = dict(r["status_before"])
        r["readback_verified"] = True

    def release(self, saved):
        r = self.evidence
        _need(
            self.digest
            and r.get("readback_verified") is True
            and not r.get("release_requested")
        )
        _need(saved == Saved(self.reader.segment.tag, self.digest))
        self.check(2.6)
        r.update(stage="release", release_requested=True)
        key = self.key
        crc = r["status_before"]["crc32"]
        _need(
            self.query(f"WFREE {key} {crc} SAVED") == f"@WFREE 1 {key} {crc} RELEASED"
        )
        r["release_ack"] = True
        r["snapshot_to_release_ms"] = round((self.clock() - self.started) * 1000, 3)
