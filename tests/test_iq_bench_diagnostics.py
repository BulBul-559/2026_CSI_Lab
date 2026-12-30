"""Offline checks for the next mixed-receiver bench. No device access."""

import hashlib
import json

import pytest
from test_iq_dual_build import _image
from test_iq_events import fixture
from test_iq_first import PACKED, _item
from test_iq_mixed_anchor import config

from csi_lab.hardware.iq_anchor import receiver_models
from tools.acceptance import iq_anchor as cli
from tools.acceptance import iq_anchor_report, iq_pair_h5
from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_build_bench import NO_ANNOUNCE, PRIORITY_MARKER, PRIORITY_TAIL


def _extend(target, app, *markers):
    data = _image(target, app, bench=True)[:-32] + b"\0".join(
        m.encode() for m in markers
    )
    return data + hashlib.sha256(data).digest()


def test_diagnostic_builds_do_not_replace_the_first_latency_batch():
    for target in ("c5", "s31"):
        image = _extend(target, "csi", NO_ANNOUNCE, "@ILAT ")
        result = dual.check_image(image, target, "csi", sync_bench=True)
        assert NO_ANNOUNCE in result["commands"]
        with pytest.raises(ValueError):
            dual.check_image(image, target, "csi")
        with pytest.raises(ValueError):
            dual.check_image(
                _extend(target, "csi", "@IFIRST 1 "), target, "csi", sync_bench=True
            )
    assert (
        dual.report_directory(True, False, latency=True).name == "iq-dual-bench-latency"
    )
    new = dual.report_directory(True, False, latency=True, quiet=True, first=True)
    assert new.name == "iq-dual-bench-quiet"
    assert new == dual.report_directory(
        True, False, quiet=True, latency=True, s31_rx_bench=True
    )
    assert new != dual.report_directory(
        True, False, quiet=True, latency=True, tail_plan="priority", pair_target="c5"
    )
    assert new != dual.report_directory(True, False, first=True)
    for target in ("c5", "s31"):
        assert new != dual.report_directory(True, False, quiet=True, pair_target=target)
    assert new == dual.report_directory(
        True, False, quiet=True, first=True, pair_target="c5"
    )
    assert new == dual.report_directory(
        True, False, quiet=True, s31_rx_bench=True, pair_target="s31"
    )
    frozen = dual.report_directory(True, False, latency=True)
    for target in ("c5", "s31"):
        assert frozen != dual.report_directory(
            True, False, latency=True, pair_target=target
        )
    assert frozen == dual.report_directory(
        True, False, latency=True, tail_plan="priority", pair_target="c5"
    )
    assert frozen == dual.report_directory(
        True, False, latency=True, s31_rx_bench=True, pair_target="s31"
    )


def test_first_requires_trace_and_priority():
    markers = ["@IFIRST 1 ", "@ITRACE 1 ", PRIORITY_MARKER]
    image = _extend("c5", "iq", *markers)
    assert (
        "@IFIRST 1 " in dual.check_image(image, "c5", "iq", sync_bench=True)["commands"]
    )
    for omitted in markers[1:]:
        with pytest.raises(ValueError):
            dual.check_image(
                _extend("c5", "iq", *(m for m in markers if m != omitted)),
                "c5",
                "iq",
                sync_bench=True,
            )


def test_bench_capabilities_bound_before_any_uart_operation(tmp_path):
    w, tx, a, b = config(tmp_path)
    args = (w, tx, [a, b], tmp_path, [2000, 4500])
    old = cli.layout(*args)
    assert "no_announce" not in old and "first_anomaly" not in old
    for name in ("c5", "s31"):
        path = tmp_path / f"{name}-pair.json"
        pair = json.loads(path.read_bytes())
        pair["csi"]["commands"].extend([NO_ANNOUNCE, "@ILAT "])
        path.write_text(json.dumps(pair))
        if name == "c5":
            with pytest.raises(ValueError, match="心跳"):
                cli.layout(*args)
    quiet = cli.layout(*args)
    assert quiet["no_announce"] is True and "first_anomaly" not in quiet
    path = tmp_path / "c5-pair.json"
    pair = json.loads(path.read_bytes())
    pair["iq"]["commands"].append("@IFIRST 1 ")
    path.write_text(json.dumps(pair))
    plan = cli.layout(*args)
    assert plan["first_anomaly"] is True and plan["tx_latency"] is True
    assert len({cli.fingerprint(p) for p in (old, quiet, plan)}) == 3
    public = json.loads(json.dumps(plan))
    assert iq_pair_h5._plan(public) == public
    swapped = {**public, "trace_tail": list(dual.FIRST_PRIORITY_TAIL)}
    with pytest.raises(ValueError, match="第二版"):
        iq_pair_h5._plan(swapped)
    with pytest.raises(ValueError, match="第二版"):
        cli.diagnostic_flags(swapped)
    for bad in ({"no_announce": 1}, {"first_anomaly": False}, {"trace_tail": []}):
        with pytest.raises(ValueError):
            receiver_models({**plan, **bad})
    pair.pop("priority_plan")
    path.write_text(json.dumps(pair))
    with pytest.raises(ValueError, match="重组定位"):
        cli.layout(*args)
    assert not w.messages and not w.history


def test_missing_or_forged_diagnostic_cannot_recover_failed_payload(tmp_path):
    folder, _ = fixture(tmp_path)
    for path in [folder / "reservation.json", folder / "result.json"]:
        record = json.loads(path.read_bytes())
        plan = record["plan"]
        plan.update(
            no_announce=True, first_anomaly=True, trace_tail=list(PRIORITY_TAIL)
        )
        if "round" in record:
            r = record["round"]
            r["plan_hash"] = cli.fingerprint(plan)
            item = r["receivers"][plan["rx"][0]]
            item.update(verified=False, receipt="IQ8CHAIN 179456 step 25 ready 0")
        path.write_text(json.dumps(record))
    for status in ["missing", "rejected"]:
        if status == "rejected":
            item["first_anomaly"] = "arbitrary UART content"
            path.write_text(json.dumps(record))
        row = iq_anchor_report.inspect(folder)
        assert row["profile"]["no_announce"] and row["profile"]["first_anomaly"]
        assert row["first_anomalies"] == {"rx0": {"status": status}}
        assert row["complete_payloads"] == 1
        assert "RX_PAYLOAD_UNVERIFIED" in row["errors"]
        assert "arbitrary UART content" not in json.dumps(row)

    # A confirmed packed match is a diagnostic only. The failed receiver
    # never acquires bytes or a passing verdict, even in a replay.
    from tools.acceptance import iq_timing_view

    failed = _item()
    failed.pop("raw")
    failed["first_anomaly"] = PACKED.replace("1 17 PACKED", f"1 {r['round_no']} PACKED")
    for key in ("bytes", "file", "sha256", "payload_sha256"):
        item.pop(key, None)
    item.update(failed)
    path.write_text(json.dumps(record))
    row = iq_anchor_report.inspect(folder)
    position = row["first_anomalies"]["rx0"]
    assert position["status"] == "bound" and position["index"] == 114688
    assert row["complete_payloads"] == 1 and not row["same_event_verified"]
    dest = tmp_path / "review.html"
    iq_timing_view.render([folder], dest)
    html = dest.read_text(encoding="utf-8")
    assert "已关闭自动心跳" in html and "完整原件 1 / 2" in html
    assert "样本 114688" in html and "可能碰撞" in html and "@IFIRST" not in html
