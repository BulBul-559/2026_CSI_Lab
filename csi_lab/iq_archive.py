"""Immutable IQ8 segments. Keep failed bytes as evidence, never as a passing CSI row."""

import io
import json
import re
import zlib

from . import iq_capture_blocks as blocks
from . import iq_capture_remote as remote
from . import objects
from .http import Problem, require
from .signal.iq import preview, snapshot_quality
from .signal.iq_receipt import verify_capture
from .store import emit, encode, now, one, rows, uid


def detail(cx, key):
    row = one(cx, "SELECT * FROM iq_run WHERE run_id=?", key)
    require(row, 404, "NOT_FOUND", "找不到 IQ 录制")
    row["snapshot"] = json.loads(row["snapshot"])
    row["recovery"] = json.loads(row["recovery"])
    return row


def result(cx, key):
    row = detail(cx, key)
    row["segments"] = rows(
        cx, "SELECT * FROM iq_segment WHERE run_id=? ORDER BY round_no,lane", key
    )
    for segment in row["segments"]:
        for field in ("metadata", "quality"):
            segment[field] = json.loads(segment[field])
    row["reviews"] = rows(cx, "SELECT * FROM iq_review WHERE run_id=?", key)
    return row


def update(cx, key, state, *, error=None):
    version = cx.execute(
        """UPDATE iq_run SET state=?,error=?,version=version+1,updated_at=?
        WHERE run_id=? RETURNING version""",
        (state, error, now(), key),
    ).fetchone()[0]
    emit(cx, "iq." + state, key, version)


def _capture_error(spec, n, raw, meta):
    """The same board evidence is required at acquisition and after archiving."""
    pre = spec["preflight"]
    try:
        check = (
            remote.verify_capture if pre.get("readout") == "iqw1" else verify_capture
        )
        receipt = check(
            raw, meta.get("receipt"), pre["sample_count"], pre["sample_rate_hz"]
        )
        if (
            receipt["board"] != spec["model"]
            or pre.get("readout") != meta.get("readout")
            or any(
                meta.get(k) != pre[k]
                for k in (
                    "physical_id",
                    "board",
                    "profile",
                    "iq_elf",
                    "sample_count",
                    "sample_rate_hz",
                    "center_hz",
                    "order",
                    "order_verified",
                )
            )
            or any(k in meta and meta[k] != receipt[k] for k in ("sha256", "crc32"))
            or meta.get("bytes_received", len(raw)) != len(raw)
            or not re.fullmatch("[0-9a-f]{16}", meta.get("boot_id") or "")
            or meta.get("application") != "iq"
            or meta.get("verified", True) is not True
        ):
            return "IQ_IDENTITY_CHANGED"
        if pre["application"] == "iq" and meta.get("boot_id") != pre["boot_id"]:
            return "IQ_BOOT_CHANGED"
        if pre["application"] == "csi" and meta.get("boot_id") == pre["boot_id"]:
            return "IQ_BOOT_CHANGED"
        if meta.get("round") != n:
            return "IQ_ROUND_MISMATCH"
    except (ValueError, TypeError):
        return "IQ_DATA_GAP"
    return None


def _axis(run, n, segment, raw, error=None):
    pre = run["snapshot"]["preflight"]
    count = pre["sample_count"]
    received = len(raw) // 2
    # REC has no per-block offsets. One missing byte can shift every subsequent
    # I/Q pair. Only the byte deficit is known, not a missing suffix in time.
    missing = 2 * count - len(raw)
    unlocated = missing > 0 and pre.get("readout") not in ("iqw1", "iqb1")
    return {
        "item_id": run["item_id"],
        "round_id": str(n),
        "segment_id": segment,
        "rate_hz": pre["sample_rate_hz"],
        "center_hz": pre["center_hz"],
        "order": pre["order"],
        "order_verified": pre["order_verified"],
        "sample_count": received,
        "expected_pairs": count,
        "byte_count": len(raw),
        "first_sample": 0,
        "encoding": "int8-interleaved",
        "crc32": f"{zlib.crc32(raw):08x}",
        "crc_scope": "received_bytes",
        "timebase": "segment_sample_index",
        "gaps": [[received, count]] if missing > 0 and not unlocated else [],
        **({"gap_location": "unknown", "missing_bytes": missing} if unlocated else {}),
        "valid_range": [0, 0 if error or missing else count],
    }


def save(store, run, n, raw, meta, forced_error=None, *, journal=None):
    """Install before resuming the board iterator. Reject inconsistent identities."""
    obj = objects.install(store, raw, "application/octet-stream")
    spec = run["snapshot"]
    pre = spec["preflight"]
    count = pre["sample_count"]
    error = forced_error or _capture_error(spec, n, raw, meta)
    radio = pre.get("readout") == "iqw1"
    segmented = radio or pre.get("readout") == "iqb1"
    matches = remote.matches if radio else blocks.matches
    segment = (meta.get("segment_id") if segmented else None) or uid()
    if (
        segmented
        and not error
        and (
            not journal
            or len(journal.receipts) != n
            or not matches(run, n, segment, meta, journal.receipts[-1], released=False)
        )
    ):
        error = "IQW1_SEGMENT_MISMATCH" if radio else "IQB1_SEGMENT_MISMATCH"
    quality = {}
    if not error:
        quality = snapshot_quality(raw, pre["sample_rate_hz"], pre["order"])
        if not pre["order_verified"]:
            quality["warnings"].append("I/Q 分量顺序未标定，波形仅供参考")
        if radio:
            quality["warnings"].append(
                "无线监听为试验档位，采样窗口内的射频静默尚未验证"
            )
        elif segmented:
            quality["warnings"].append("IQB1 分块回读为试验档位，尚未完成正式验收")
    quality.setdefault("warnings", [])
    quality.update(
        policy="iq-snapshot/1",
        expected_pairs=count,
        received_pairs=len(raw) // 2,
        valid_pairs=0 if error else count,
        sync="not_applicable",
        integrity_error=error,
        recommendation="reject"
        if error
        else "review"
        if quality["warnings"]
        else "save",
    )
    evidence = {k: v for k, v in meta.items() if k not in ("quality", "recovery")}
    if "recovery" in meta:
        evidence["recovery_at_receive"] = meta["recovery"]
    metadata = {
        **_axis(run, n, segment, raw, error),
        "bandwidth_hz": None,
        "gain_db": None,
        "spectrum_direction": None,
        "hardware_start_time": None,
        "unmeasured_reason": "快照回执未给出这些射频及硬件时基参数",
        "sha256": obj.sha256,
        "board_receipt": evidence,
    }
    with store.transaction(True) as cx:
        asset = objects.register(cx, obj, "iq_segment", segment, "raw")
        cx.execute(
            """INSERT INTO iq_segment
               (run_id,round_no,segment_id,asset_id,metadata,quality,error,created_at,lane)
               VALUES(?,?,?,?,?,?,?,?,1)""",
            (
                run["run_id"],
                n,
                segment,
                asset,
                encode(metadata),
                encode(quality),
                error,
                now(),
            ),
        )
        current = detail(cx, run["run_id"])
        if segmented and not error:
            # If the Hub dies at WFREE or QBSAVE, keep the full history
            # through this checkpoint. Never infer a release from a raw file.
            checkpoint = encode(
                {"recovery": "release_unconfirmed", pre["readout"]: journal.receipts}
            )
            cx.execute(
                "UPDATE iq_run SET recovery=? WHERE run_id=?",
                (checkpoint, run["run_id"]),
            )
        update(cx, run["run_id"], current["state"])
    if segmented and not error:
        # Do not acknowledge until the committed segment resolves to the
        # exact durable bytes, including a matching owner and sample axis.
        with store.transaction() as cx:
            row = one(
                cx,
                """SELECT a.*,s.metadata,r.recovery FROM iq_segment s JOIN asset a USING(asset_id)
                JOIN iq_run r USING(run_id)
                JOIN asset_usage u USING(asset_id)
                WHERE s.run_id=? AND s.segment_id=? AND u.owner_type='iq_segment'
                AND u.owner_id=s.segment_id AND u.purpose='raw'""",
                run["run_id"],
                segment,
            )
            if (
                not row
                or row["recovery"] != checkpoint
                or row["metadata"] != encode(metadata)
                or objects.load(store, row) != raw
            ):
                raise ValueError(f"{pre['readout'].upper()} 归档复读不一致，未确认释放")
        journal.acknowledge(raw)
    return error


def _raw(store, cx, segment):
    obj = one(
        cx,
        """SELECT a.* FROM asset a JOIN asset_usage u USING(asset_id)
        WHERE asset_id=? AND u.owner_type='iq_segment' AND u.owner_id=? AND u.purpose='raw'""",
        segment["asset_id"],
        segment["segment_id"],
    )
    meta = segment["metadata"]
    try:
        if not obj or not isinstance(meta, dict) or obj["sha256"] != meta.get("sha256"):
            raise ValueError("段引用错误")
        raw = objects.load(store, obj)
    except (OSError, ValueError) as exc:
        raise Problem(409, "IQ_DIGEST_MISMATCH", "IQ 原始对象丢失或内容已变化") from exc
    return raw


def _load(store, cx, run, segment):
    raw = _raw(store, cx, segment)
    meta = segment["metadata"]
    # The object digest covers bytes only. Never trust a second, inconsistent
    # sample axis, device identity or receipt supplied by the segment record.
    n = segment["round_no"]
    quality = segment["quality"]
    try:
        axis = _axis(run, n, segment["segment_id"], raw)
        evidence = meta["board_receipt"]
        valid = (
            1 <= n <= run["rounds"] == run["snapshot"]["plan"]["capture"]["rounds"]
            and encode(axis) == encode({k: meta[k] for k in axis})
            and isinstance(evidence, dict)
            and not _capture_error(run["snapshot"], n, raw, evidence)
            and evidence["boot_id"]
            == run["segments"][0]["metadata"]["board_receipt"]["boot_id"]
            and quality["integrity_error"] is None
            and quality["expected_pairs"]
            == quality["received_pairs"]
            == quality["valid_pairs"]
            == len(raw) // 2
        )
        if valid and (evidence.get("readout") == "iqw1" or "iqw1" in run["recovery"]):
            valid = remote.verified_run(run, n, segment["segment_id"], evidence)
        elif valid and (evidence.get("readout") == "iqb1" or "iqb1" in run["recovery"]):
            proofs = run["recovery"]["iqb1"]
            valid = (
                isinstance(proofs, list)
                and len(proofs) >= n
                and blocks.matches(
                    run,
                    n,
                    segment["segment_id"],
                    evidence,
                    proofs[n - 1],
                    released=True,
                )
            )
    except (KeyError, ValueError, TypeError):
        valid = False
    require(
        valid,
        409,
        "IQ_EVIDENCE_MISMATCH",
        f"第 {n} 轮 IQ 归档信息与设备回执或采集计划不符",
    )
    return raw


def _anchor(run):
    return run["snapshot"]["preflight"].get("readout") == "anchor"


def waveform(store, cx, key, round_no, lane=1):
    run = result(cx, key)
    segment = next(
        (s for s in run["segments"] if s["round_no"] == round_no and s["lane"] == lane),
        None,
    )
    require(segment, 404, "NOT_FOUND", "本轮没有可回放的 IQ 段")
    require(not segment["error"], 409, "IQ_DATA_GAP", "原始段未通过完整性检查")
    meta = segment["metadata"]
    if _anchor(run):
        from . import iq_anchor_archive

        return iq_anchor_archive.waveform(store, cx, run, segment)
    raw = _load(store, cx, run, segment)
    return {
        **preview(raw, meta["rate_hz"], meta["order"]),
        "quality": segment["quality"],
        "order_verified": meta["order_verified"],
        "center_hz": meta["center_hz"],
        "verified": True,
    }


def _parts(store, cx, run):
    require(
        len(run["segments"]) == run["rounds"]
        and all(
            not s["error"] and s["round_no"] == n
            for n, s in enumerate(run["segments"], 1)
        ),
        409,
        "IQ_DATA_GAP",
        "IQ 段数或校验异常",
    )
    for s in run["segments"]:
        yield _load(store, cx, run, s), s["metadata"]


def verify(store, cx, run):
    if _anchor(run):
        from . import iq_anchor_archive

        return iq_anchor_archive.verify_review(store, cx, run)
    # Review does not need to hold a full multi-round export in memory.
    for _ in _parts(store, cx, run):
        pass


def export(store, cx, key, *, research=False):
    from .signal.iq_h5 import write_package

    run = result(cx, key)
    require(
        run["state"] in ("pending_review", "accepted", "rejected"),
        409,
        "IQ_INCOMPLETE",
        "仅完整的 IQ 录制可以导出为快照包",
    )
    require(
        run["state"] == "accepted" or research,
        409,
        "IQ_RESEARCH_ONLY",
        "未通过审核的完整组仅允许显式研究导出",
    )
    require(
        [review["decision"] for review in run["reviews"]]
        == ([] if run["state"] == "pending_review" else [run["state"]]),
        409,
        "IQ_EVIDENCE_MISMATCH",
        "IQ 审核记录与当前结论不符",
    )
    if _anchor(run):
        from . import iq_anchor_archive

        return iq_anchor_archive.export(store, cx, run, research=research)
    parts = list(_parts(store, cx, run))
    manifest = {k: v for k, v in run.items() if k not in ("segments", "client_id")}
    manifest.update(
        source="listen",
        purpose="research" if research else "reviewed_snapshot",
        recovery={k: v for k, v in run["recovery"].items() if k != "decode_status"},
        bs=[],
        sync="not_applicable",
        quality={str(s["round_no"]): s["quality"] for s in run["segments"]},
    )
    data = io.BytesIO()
    write_package(data, manifest, parts)
    return data.getvalue()
