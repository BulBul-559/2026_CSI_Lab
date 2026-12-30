"""Offline per-frame TX and dual RX diagnostics. Never infer or change acceptance.

Pass trusted rounds or batch roots, with one --partial PRIVATE per completed
failed-round decode. Match by the bound result digest, never by folder name.
--dual-ltf selects the conventional decoder-dual-ltf exchanges only.
"""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from csi_lab.signal.iq_events import LABELS, SAMPLES_US, SEARCH_US

from . import iq_anchor_report as report
from . import iq_partial
from .iq_anchor import fingerprint
from .iq_events import _require
from .iq_he import _read
from .iq_pair_h5 import _source
from .iq_wired import _private

_REASON = {
    "TIMEOUT": "等待超时",
    "LATE_ACK": "回调超限",
    "NACK": "回调拒绝",
    "LATE": "错过提交期限",
    "SEND": "发送调用失败",
    "EXPIRED": "授权过期",
    "HOME": "返回控制信道失败",
    "UNKNOWN": "原因未知",
}
_CALLBACK = {"accepted": "成功", "rejected": "拒绝", "unknown": "状态未知"}
_LATENCY = {
    "bound": "API 已核对",
    "missing": "API 缺记录",
    "rejected": "API 记录未通过核对",
}


def _sent(row, trial):
    """Normalize independently checked ITIME. None means no trustworthy prefix."""
    if row["tx_timing_verified"]:
        events = {}
        for item in trial["times"]:
            label = f"D{int(item['slot'])}" if item["kind"] == "D" else item["kind"]
            when = item["scheduled_us"]
            events[label] = {
                "scheduled_us": when,
                "submitted_delta_us": item["submitted_us"] - when,
                "callback_delta_us": item["callback_us"] - when,
                "callback_status": "accepted",
            }
        return events, "发射时序已核对"
    if "NOT_STARTED" in row["errors"] and trial["sent"] is False:
        return {}, "未启动"
    failure = row["tx_failure"]
    if not failure or failure["evidence"] != "bound":
        return None, "原因未知 · 发射记录缺失或未通过核对"
    stage = failure["stage"]
    reason = failure["reason"]
    return failure["events"], (
        f"<strong>失败 · {stage if stage != 'UNKNOWN' else '阶段未知'} · {_REASON[reason]} ({reason})</strong>"
    )


def _locations(folder, row, decoded, dual_ltf):
    """Only return checked sample positions. No display of detector-only peaks."""
    if decoded:
        view = iq_partial.inspect(folder, decoded)
        failure = row["tx_failure"]
        _require(
            view["failure_stage"] == failure["stage"]
            and view["failure_reason"] == failure["reason"],
            "FAILURE_CHANGED",
        )
        return (
            [{h["label"]: h for h in rx["frames"]} for rx in view["receivers"]],
            "失败轮定位 · " + ("双长训练" if view.get("detector") else "原搜索"),
        )
    if row["same_event_verified"]:
        exchange = folder / ("decoder-dual-ltf" if dual_ltf else "decoder")
        record, audit, _, _ = _source(folder, exchange)
        _require(fingerprint(record) == row["_record"], "RESULT_CHANGED")
        return (
            [audit["receivers"][k]["decoded"] for k in record["plan"]["rx"]],
            "完整轮解码 · " + ("双长训练" if dual_ltf else "原搜索"),
        )
    if not row["both_payloads"] or "PAYLOAD_NOT_CONFIRMED" in row["errors"]:
        return None, "双路原件未核实"
    if not row["tx_timing_verified"] or "NO_INDEPENDENT_DECODE" in row["errors"]:
        return None, "未提供独立解码"
    return None, "解码未核实"


def _clock(target, delta, limit):
    if delta is None:
        return "时间未知"
    detail = f"Δ {delta:+d}"
    if delta > limit:
        detail = f"<strong>{detail} · 超限</strong>"
    return f"{target + delta}<small>{detail}</small>"


def _api(item):
    if not item:
        return "记录未知"
    wait = item["submit_to_api_us"]
    before = f"提交后 {wait} · " if wait is not None else ""
    return (
        f"{item['api_enter_us']} → {item['api_return_us']}"
        f"<small>{before}耗时 {item['api_duration_us']}</small>"
    )


def _callback(label, event, api):
    value = _clock(
        event["scheduled_us"], event["callback_delta_us"], report._tx_limits(label)[1]
    )
    note = _CALLBACK[event["callback_status"]]
    if api:
        if api["callback_before_return"]:
            note += " · 早于返回"
        elif api["after_return_us"] is not None:
            note += f" · 返回后 {api['after_return_us']}"
    return f"{value}<small>{note}</small>"


def _rx(receivers, index, label, nominal):
    if label == "R":
        return "窗前参考"
    if receivers is None:
        return "位置未知"
    hit = receivers[index].get(label)
    if not hit:
        return "未解出"
    delta = hit["first"] / SAMPLES_US - nominal
    note = f"Δ {delta:+.2f} µs"
    if abs(delta) > SEARCH_US:
        note = f"<strong>{note} · 超窗</strong>"
    return f"[{hit['first']}, {hit['end']})<small>{note}</small>"


def _intervals(index, slots, sent, receivers, models):
    """Compare adjacent frames on each clock separately. Never span a missing event."""
    if not sent or not receivers:
        return
    labels = [name for name, us in zip(LABELS, slots, strict=True) if us]
    for a, b in pairwise(labels):
        if any(
            label not in series for label in (a, b) for series in [sent, *receivers]
        ):
            continue
        left, right = sent[a], sent[b]
        if any(
            t["callback_delta_us"] is None or t["callback_status"] != "accepted"
            for t in (left, right)
        ):
            continue
        gap = right["scheduled_us"] - left["scheduled_us"]
        durations = [
            gap + right[key] - left[key]
            for key in ("submitted_delta_us", "callback_delta_us")
        ] + [(rx[b]["first"] - rx[a]["first"]) / SAMPLES_US for rx in receivers]
        if min(durations) <= 0:
            continue
        yield (index, a, b, models, gap, durations)


def _interval_chart(intervals):
    if not intervals:
        return ""
    # All rows share a linear scale. Quantization on the local Rx clocks is
    # 0.05 us. Avoid subtracting timestamps taken on different clocks.
    scale = max(max(gap, *values) for _, _, _, _, gap, values in intervals)
    cards = []
    for index, a, b, models, gap, values in intervals:
        names = ["提交", "回调", f"1 · {models[0]}", f"2 · {models[1]}"]
        bars = "".join(
            f'<div class="bar"><b>{name}</b><div class="track">'
            f'<i style="width:{100 * value / scale:.5f}%"></i>'
            f'<em style="left:{100 * gap / scale:.5f}%"></em></div>'
            f"<output>{value:.2f}</output></div>"
            for name, value in zip(names, values, strict=True)
        )
        cards.append(
            f"<article><h3>记录 {index:02d}　{a} → {b}</h3>"
            f"<small>计划间隔 {gap} µs</small>{bars}</article>"
        )
    return (
        "<h2>相邻帧间隔 · µs</h2>"
        "<p>竖线标出计划间隔。各设备分别用自己的时钟计算，接收端取相邻前导起点之差。"
        "只展示两路都解出、两帧都有成功回调的相邻项。间隔相近不能证明两路同时开始采样。</p>"
        '<div class="intervals">' + "".join(cards) + "</div>"
    )


def _frames(slots, sent, latency, receivers):
    for label, nominal in [("R", 0), *zip(LABELS, slots, strict=True)]:
        if not nominal and label != "R":
            continue
        event = sent.get(label) if sent is not None else None
        api = latency["events"].get(label)
        slot = f"<small>{nominal} µs</small>" if nominal else ""
        header = f'<tr><th scope="row">{label}{slot}</th>'
        if not event and not api:
            absent = "未提交" if sent is not None else "提交未知"
            yield header + f'<td colspan="6">{absent}</td></tr>'
            continue
        if event:
            submit = _clock(
                event["scheduled_us"],
                event["submitted_delta_us"],
                report._tx_limits(label)[0],
            )
            callback = _callback(label, event, api)
        else:
            # SEND can fail before a frame joins the ITIME prefix.
            submit = "未提交"
            callback = "未入队"
        cells = [
            str(event["scheduled_us"]) if event else "—",
            submit,
            _api(api),
            callback,
            *(_rx(receivers, i, label, nominal) if event else "—" for i in range(2)),
        ]
        yield header + "".join(f"<td>{value}</td>" for value in cells) + "</tr>"


def _group(index, folder, row, decoded, dual_ltf):
    result = _read(folder / "result.json")
    _require(row["_record"] == fingerprint(result), "RESULT_CHANGED")
    trial = result["round"]
    sent, status = _sent(row, trial)
    latency = row.get("tx_latency", {"status": None, "events": {}})
    receivers, decode_note = _locations(folder, row, decoded, dual_ltf)
    _require(
        row["_record"] == fingerprint(_read(folder / "result.json")), "RESULT_CHANGED"
    )
    profile = row["profile"]
    # Fixed vocabulary and validated numbers only. Never include wire logs,
    # identifiers, file names or arbitrary decoder / operator strings.
    models = profile.get("rx_models", ["C5", "C5"])
    _require(models in (["C5", "C5"], ["C5", "S31"], ["S31", "C5"]), "MODELS")
    sender = profile.get("tx_model")
    _require(sender in (None, "C5", "S31"), "MODELS")
    notes = [
        f"记录 {index:02d} · 板端轮号 {trial['round_no']}",
        status,
        *([f"发射 {sender}"] if sender else []),
        "按 R 回调排程" if profile.get("tx_origin") else "按 R 提交排程",
        _LATENCY.get(latency["status"], "无 API 记录"),
        f"接收 1 / 2　{models[0]} / {models[1]}",
        decode_note,
        "已恢复" if row["restored"] else "恢复未知",
    ]
    if "STOP_UNCONFIRMED" in row["errors"]:
        notes.append("停止未确认")
    if profile.get("no_announce"):
        notes.append("已关闭自动心跳")
    if profile.get("retained_bench"):
        notes.append("C5 有线缓存核验")
    notes.append(f"完整原件 {row['complete_payloads']} / 2")
    for key, match in row.get("first_anomalies", {}).items():
        prefix = f"接收 {int(key[2:]) + 1} · "
        source = match.get("source")
        if source in ("PACKED", "RAW"):
            kind = (
                "压缩值与空位标记相同，可能碰撞"
                if source == "PACKED"
                else "原始空位标记"
            )
            notes.append(f"{prefix}样本 {match['index']} · {kind}")
        else:
            notes.append(
                prefix + ("重组阶段无命中" if source == "NONE" else "重组诊断未核实")
            )
    summary = "".join(f"<span>{text}</span>" for text in notes)
    frames = list(_frames(profile["schedule_us"], sent, latency, receivers))
    header = f'<tr><th colspan="7" scope="rowgroup">{summary}</th></tr>'
    return (
        "<tbody>" + header + "".join(frames) + "</tbody>",
        len(frames),
        list(_intervals(index, profile["schedule_us"], sent, receivers, models)),
    )


_PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>IQ 双收台架 · 逐帧时序</title>
<style>
:root{color-scheme:light dark;--fg:#102541;--sub:#455d77;--bg:#f2f6fb;--card:white;
--line:#d3dfeb;--bad:#a32936;--blue:#003a86}
@media(prefers-color-scheme:dark){:root{--fg:#edf3ff;--sub:#b9cbe4;--bg:#0c1727;
--card:#14263a;--line:#38506c;--bad:#ffacb3;--blue:#183f70}}
body{background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,sans-serif;
margin:clamp(12px,3vw,48px) auto;padding:0 12px;max-width:1420px}
h1{font-size:1.5rem;margin:0}p{color:var(--sub);margin:8px 0}
h2{font-size:1.15rem;margin:24px 0 4px}h3{font-size:1rem;margin:0}
.intervals{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr))}
article{border:1px solid var(--line);border-radius:10px;background:var(--card);padding:16px;break-inside:avoid}
article small{margin:2px 0 10px}
.bar{display:grid;align-items:center;grid-template-columns:4.4em 1fr 5em;gap:8px;font-size:14px;line-height:1.9}
.bar b{font-weight:500;color:var(--sub)}output{text-align:right;font-variant-numeric:tabular-nums}
.track{height:9px;background:var(--bg);position:relative}
.track i{background:#3769b2;height:100%;display:block;border-radius:0 3px 3px 0}
.bar:nth-last-child(-n+2) i{background:#298c85}
.track em{position:absolute;top:-3px;bottom:-3px;border-left:1px solid var(--fg)}
@media print{.track{print-color-adjust:exact}}
section{overflow:auto;border:1px solid var(--line);border-radius:10px;margin-top:18px;
max-height:80vh;background:var(--card)}
table{width:100%;border-collapse:separate;border-spacing:0;font-variant-numeric:tabular-nums}
th,td{padding:9px 14px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--line)}
thead th{position:sticky;top:0;color:white;background:var(--blue);z-index:2}
th[scope=row]{position:sticky;left:0;background:var(--card);border-right:1px solid var(--line)}
th[colspan]{background:var(--bg);white-space:normal;font-weight:500}
span{display:inline-block;margin-right:18px;font-size:14px}
span:first-child,span:nth-child(2){font-weight:700}
strong{color:var(--bad)}small{display:block;font-weight:400;font-size:13px;color:var(--sub)}
@media print{section{max-height:none;overflow:visible}th,td{padding:3px;font-size:10px}
small,span{font-size:9px}thead th{position:static;color:var(--fg)}tr{break-inside:avoid}}
</style>
<h1>IQ 双收台架 · 逐帧时序</h1>
<p>仅供离线定位。迟到的成功回调、已解出的帧都保留原失败结论。此表不判定采集合格或同步。</p>
<p>发射端以参考帧 R 提交为 0，单位 µs。提交和回调的 Δ 相对排程目标。
R 回调上限 4000 µs，其余帧提交与回调上限分别为 200 和 500 µs。API 起止不代表空口时刻。</p>
<p>接收端按各自采样窗从 0 数样本对，区间不含右端。Δ 为前导起点减去首列所列的名义时隙，
超过 ±400 µs 标记超窗。两路均未平移。未解出不代表没有发射。</p>
<section tabindex="0" aria-label="逐轮时序，可横向滚动"><table aria-label="双收逐帧时序">
<thead><tr><th>帧 · 时隙</th><th>目标</th><th>提交</th><th>API 进入 → 返回</th>
<th>回调</th><th>接收 1 · 样本对</th><th>接收 2 · 样本对</th></tr></thead>
"""


def render(roots, write, *, partial=(), dual_ltf=False):
    dest = Path(write)
    _require(dest.suffix.lower() == ".html" and not dest.exists(), "NEW_HTML_REQUIRED")
    destination = dest.resolve()
    _require(
        not any(
            (d / "request.json").exists() or (d / "reservation.json").exists()
            for d in destination.parents
        ),
        "PRIVATE_DESTINATION",
    )
    folders = report._folders(roots)
    pending = {}
    for exchange in map(Path, partial):
        _require(
            not destination.is_relative_to(exchange.resolve()), "PRIVATE_DESTINATION"
        )
        key = _read(exchange / "request.json")["source_sha256"]
        _require(key not in pending, "DUPLICATE_HANDOFF")
        pending[key] = exchange
    seen, seen_rounds = set(), set()
    groups, intervals = [], []
    count = 0
    for folder in folders:
        _require(not destination.is_relative_to(folder), "PRIVATE_DESTINATION")
        row = report.inspect(folder, dual_ltf=dual_ltf)
        if row is None:
            continue
        _require(
            row["profile"]
            and ("_round" in row or "NOT_STARTED" in row["errors"])
            and "MISSING_OR_INVALID_ROUND" not in row["errors"],
            "UNBOUND_ROUND",
        )
        _require(
            row["id"] not in seen and row.get("_round") not in seen_rounds,
            "DUPLICATE_ROUND",
        )
        seen.add(row["id"])
        if "_round" in row:
            seen_rounds.add(row["_round"])
        group, n, gaps = _group(
            len(groups) + 1, folder, row, pending.pop(row["_record"], None), dual_ltf
        )
        groups.append(group)
        intervals.extend(gaps)
        count += n
    _require(groups and not pending, "MISSING_ROUND")
    page = _PAGE.replace(
        "<section tabindex", _interval_chart(intervals) + "<section tabindex"
    )
    _private(dest, (page + "".join(groups) + "</table></section></html>\n").encode())
    return {"rounds": len(groups), "frames": count, "partial_exchanges": len(partial)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--write", type=Path, required=True)
    parser.add_argument("--partial", action="append", type=Path, default=[])
    parser.add_argument("--dual-ltf", action="store_true")
    try:
        result = render(**vars(parser.parse_args(argv)))
    except report.INVALID:
        parser.error(
            "原始轮次、独立解码或输出位置不符合要求，请核对记录并指定新 HTML 文件"
        )
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
