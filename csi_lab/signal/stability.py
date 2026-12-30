"""Static-window health on active CSI tones. No mutation, decisions or filtering."""

import itertools

import numpy as np

VERSION = "static-1"


def _rms(x):
    return np.sqrt(np.mean(x * x, axis=-1))


def _span(values):
    low, high = np.percentile(values, [5, 95])
    return float(high - low)


def _phase(h, k):
    """Estimate phase variability relative to a typical *measured* frame.

    The correlations between a bounded set of candidates choose an anchor only.
    Correct the relative ramp from short to long baselines, never across DC.
    Circular centering avoids wrap spikes. The time median removes the anchor
    shape, including isolated tone errors in that frame.
    """
    candidates = h[np.linspace(0, len(h) - 1, min(17, len(h)), dtype=int)]
    candidates = candidates / np.maximum(
        np.linalg.norm(candidates, axis=1, keepdims=True), 1e-12
    )
    sim = abs(np.einsum("ik,jk->ij", candidates, candidates.conj()))
    ref = candidates[np.argmax(np.median(sim, axis=1))]
    z = h * ref.conj()
    slope = np.zeros(len(h))
    # Circular direction from coordinate medians keeps a local phase
    # step at a band edge from biasing the initial ramp estimate.
    for lag in (1, max(2, len(k) // 12)):
        ok = (k[lag:] - k[:-lag]) == lag
        if not ok.any():
            continue
        pairs = z[:, lag:][:, ok] * z[:, :-lag][:, ok].conj()
        pairs /= np.maximum(np.abs(pairs), 1e-12)
        cross = np.median(pairs.real, axis=1) + 1j * np.median(pairs.imag, axis=1)
        slope += np.angle(cross * np.exp(-1j * lag * slope)) / lag
    z *= np.exp(-1j * slope[:, None] * k)
    z /= np.maximum(np.abs(z), 1e-12)
    z *= np.exp(-1j * np.angle(z.sum(axis=1)))[:, None]
    # Treat a coherent patch of changed tones as outliers to the timing
    # fit. Otherwise a burst on one side tilts the entire unaffected band.
    x = k - k.mean()
    angles = np.angle(z)
    center = np.median(angles, axis=1, keepdims=True)
    errors = (angles - center + np.pi) % (2 * np.pi) - np.pi
    scale = np.median(np.abs(errors), axis=1, keepdims=True)
    ok = np.abs(errors) <= np.maximum(np.deg2rad(10), 4 * scale)
    w = ok * (x - (ok @ x / ok.sum(axis=1))[:, None])
    correction = (errors * w).sum(axis=1) / (w * w).sum(axis=1)
    offset = ((errors - correction[:, None] * x) * ok).sum(axis=1) / ok.sum(axis=1)
    z *= np.exp(-1j * (correction[:, None] * x + center + offset[:, None]))
    template = np.median(z.real, axis=0) + 1j * np.median(z.imag, axis=0)
    phase = np.rad2deg(np.angle(z * template.conj()))
    slope += correction
    center = np.angle(np.exp(1j * slope).sum())
    excursion = np.abs(np.rad2deg(np.angle(np.exp(1j * (slope - center)))))
    return phase, excursion * np.ptp(k)


def _changes(h, k, mag, base, usable, scale, first):
    # A fixed frequency notch is part of the channel. Track variation in
    # time, masking weak phase while still looking for large amplitude spikes.
    db = 20 * np.log10(np.maximum(mag, scale * 0.01) / np.maximum(base, scale * 0.01))
    gain = np.median(db[:, usable], axis=1)
    db -= gain[:, None]
    shape = db[:, usable]
    residual, ramp = _phase(h[:, usable], k[usable])
    amp_rms = _rms(shape)
    phase_rms = _rms(residual)
    q = len(h) // 4
    drift = _rms(np.median(shape[:q], axis=0) - np.median(shape[-q:], axis=0))
    # Floor thresholds in physical units plus a robust per-tone noise floor.
    amp_limit = np.maximum(3.0, 6 * 1.4826 * np.median(np.abs(db), axis=0))
    phase_limit = np.maximum(20.0, 6 * 1.4826 * np.median(np.abs(residual), axis=0))
    delta = np.abs(mag / (10 ** (gain[:, None] / 20)) - base)
    amp_hit = (np.abs(db) >= amp_limit) & (
        delta >= scale * np.where(usable, 0.16, 0.35)
    )
    phase_hit = (np.abs(residual) >= phase_limit) & (mag[:, usable] > 0)
    cells = amp_hit.copy()
    cells[:, usable] |= phase_hit
    count = cells.sum(axis=1)
    # A jump is a boundary (one isolated packet can create two boundaries).
    edges = (
        (_rms(np.diff(shape, axis=0)) >= 1.5)
        | (_rms((np.diff(residual, axis=0) + 180) % 360 - 180) >= 10)
        | (np.abs(np.diff(gain)) >= 2)
    )
    bad = (count > 0) | (amp_rms >= 1.5) | (phase_rms >= 10) | (np.abs(gain) >= 2)
    longest = int(np.diff(np.flatnonzero(np.r_[True, ~bad, True])).max() - 1)
    ratio = np.where(amp_hit, np.abs(db) / amp_limit, 0)
    ratio[:, usable] = np.maximum(
        ratio[:, usable], np.where(phase_hit, np.abs(residual) / phase_limit, 0)
    )
    return (
        {
            "peak_packets": {
                "gain": first + int(np.abs(gain).argmax()),
                "shape": first + int(amp_rms.argmax()),
                "phase": first + int(phase_rms.argmax()),
                "ramp": first + int(ramp.argmax()),
                "cells": first + int(count.argmax()),
            },
            "gain_span_db": _span(gain),
            "gain_peak_db": float(np.max(np.abs(gain))),
            "shape_p95_db": float(np.percentile(amp_rms, 95)),
            "shape_peak_db": float(amp_rms.max()),
            "drift_db": float(drift),
            "phase_p95_deg": float(np.percentile(phase_rms, 95)),
            "phase_peak_deg": float(phase_rms.max()),
            "ramp_peak_deg": float(ramp.max()),
            "bad_cells": int(count.sum()),
            "phase_cells": int(phase_hit.sum()),
            "bad_packets": int(bad.sum()),
            "max_cells": int(count.max()),
            "longest_run": longest,
            "jumps": int(edges.sum()),
        },
        bad,
        ratio,
        db,
        residual,
        ramp,
        edges,
    )


def _checks(s, severity, end):
    """Conservative review bands, independent of the operator and P05."""
    n = s["count"]
    cells = n * s["tones"]
    checks = []

    def add(label, value, warn, alarm=False, peak=None):
        status = "retake" if alarm else "review" if warn else "stable"
        if peak and (warn or alarm):
            value += f" · 峰值包 #{s['peak_packets'][peak]}"
        checks.append({"label": label, "value": value, "status": status})

    add(
        "序号缺口",
        f"缺 {s['missing']} 个",
        s["missing"] > 0,
        s["missing"] >= max(3, n * 0.05),
    )
    if end is not None:
        crc, drops = end.get("crc_errors"), end.get("drops")
        add(
            "整段回传",
            f"CRC {crc} · 丢弃 {drops}",
            crc != 0 or drops != 0 or end.get("end_reason") != "complete",
        )
    span, peak = s["gain_span_db"], s["gain_peak_db"]
    add(
        "整体幅度",
        f"跨度 {span:.2f} · 峰偏 {peak:.2f} dB",
        span >= 1 or peak >= 1.5,
        span >= 3 or peak >= 3,
        "gain",
    )
    span, peak = s["rssi_span_db"], s["rssi_peak_db"]
    add(
        "RSSI 波动",
        f"跨度 {span:.1f} · 峰偏 {peak:.1f} dB",
        span >= 3 or peak >= 4,
        span >= 6 or peak >= 8,
        "rssi",
    )
    p, peak = s["shape_p95_db"], s["shape_peak_db"]
    add(
        "幅度形状",
        f"P95 {p:.2f} · 峰值 {peak:.2f} dB",
        p >= 0.8 or peak >= 1.5,
        p >= 1.5 or peak >= 2.5,
        "shape",
    )
    p, peak = s["phase_p95_deg"], s["phase_peak_deg"]
    add(
        "相位残差",
        f"P95 {p:.1f}° · 峰值 {peak:.1f}°",
        p >= 6 or peak >= 10,
        p >= 12 or peak >= 20,
        "phase",
    )
    d = s["drift_db"]
    add("首尾漂移", f"{d:.2f} dB", d >= 0.5, d >= 1.5)
    affected = s["bad_packets"]
    longest = s["longest_run"]
    add(
        "局部异常",
        f"{s['bad_cells']} 格 · 单包最多 {s['max_cells']} 格",
        severity >= 2
        or s["max_cells"] >= 0.05 * s["tones"]
        or s["bad_cells"] >= cells * 0.0015,
        s["max_cells"] >= 0.15 * s["tones"] or s["bad_cells"] >= cells * 0.005,
        "cells",
    )
    add(
        "受影响包",
        f"{affected}/{n} · 最长连续 {longest} 包",
        affected >= n * 0.08 or longest >= 2,
        affected >= max(4, n * 0.20) or longest >= 4,
    )
    jumps = s["jumps"]
    add("相邻突变", f"{jumps} 次", jumps > 0, jumps >= max(4, n * 0.08))
    ramp = s["ramp_peak_deg"]
    add("线性相位变化", f"全带峰偏 {ramp:.1f}°", ramp >= 90, peak="ramp")
    return checks


def assess(h, k, frames, *, first=1, end=None, target=None):
    """Check a selected window. Packet numbers refer to the sealed window."""
    n = len(h)
    seq = [f.seq for f in frames]
    missing = sum(((b - a) & 0xFFFFFFFF) - 1 for a, b in itertools.pairwise(seq))
    s = {
        "algorithm": VERSION,
        "status": "insufficient",
        "reasons": [],
        "checks": [],
        "count": n,
        "tones": len(k),
        "weak_tones": 0,
        "missing": missing,
        "gain_span_db": None,
        "shape_p95_db": None,
        "drift_db": None,
        "phase_p95_deg": None,
        "rssi_span_db": None,
        "bad_cells": 0,
        "phase_cells": 0,
        "bad_packets": 0,
        "jumps": 0,
        "longest_run": 0,
        "worst": None,
        "examples": [],
    }
    if n < 8 or len(k) < 8:
        s["reasons"] = ["至少需要 8 包和 8 个有效子载波"]
        return s
    h = h.astype(np.complex128, copy=False)
    mag = np.abs(h)
    invalid = ~np.isfinite(mag).all(axis=1) | ~mag.any(axis=1)
    if invalid.any():
        s.update(
            status="retake",
            reasons=["存在零能量或无效包"],
            bad_packets=int(invalid.sum()),
            examples=(np.flatnonzero(invalid)[:5] + first).tolist(),
        )
        return s
    base = np.median(mag, axis=0)
    scale = np.median(base)
    usable = (base >= 0.30 * scale) & (base > 0)
    s["weak_tones"] = int((~usable).sum())
    if scale <= 0 or usable.sum() < max(8, len(k) // 2):
        s["reasons"] = ["强度足够的频点不足"]
        return s

    metrics, bad, ratio, db, phase, ramp, edges = _changes(
        h, k, mag, base, usable, scale, first
    )
    rssi = np.array([f.rssi for f in frames], dtype=float)
    deviation = np.abs(rssi - np.median(rssi))
    s.update(metrics, rssi_span_db=_span(rssi), rssi_peak_db=float(deviation.max()))
    s["peak_packets"]["rssi"] = first + int(deviation.argmax())
    i, j = np.unravel_index(ratio.argmax(), ratio.shape)
    severity = ratio[i, j]
    if severity > 0:
        s["worst"] = {
            "packet": int(first + i),
            "seq": int(seq[i]),
            "k": int(k[j]),
            "delta_db": float(db[i, j]),
            "phase_deg": float(phase[i, usable[:j].sum()]) if usable[j] else None,
        }
    # Bound storage even on a 5000-packet capture. A ramp without shape
    # distortion is worth showing, but on its own never implies a rejection.
    # The return to normal after a spike is a second boundary, not a
    # second suspect packet. Keep a boundary example if neither end was bad.
    flags = bad | (ramp >= 90) | (deviation >= 4) | np.r_[False, edges & ~bad[:-1]]
    order = np.argsort(-ratio.max(axis=1), kind="stable")
    s["examples"] = (first + order[flags[order]][:5]).tolist()
    s["checks"] = _checks(s, severity, end)
    if target is not None and (first != 1 or n != target):
        s["checks"].insert(
            0,
            {
                "label": "非完整窗口",
                "value": f"仅评估第 {first}–{first + n - 1} 包，目标 {target} 包",
                "status": "review",
            },
        )
    problems = [
        c for level in ("retake", "review") for c in s["checks"] if c["status"] == level
    ]
    s["status"] = problems[0]["status"] if problems else "stable"
    s["reasons"] = [c["label"] + " " + c["value"] for c in problems]
    return s
