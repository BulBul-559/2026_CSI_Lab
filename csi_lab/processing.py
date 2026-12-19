"""Complex channel operations shared by archived and exchanged observations."""

from itertools import pairwise
from typing import Literal

import numpy as np
from pydantic import Field

from .http import Body, require

VERSION = "cfr-1"


class Options(Body):
    align: bool = False
    slope: bool = False
    template: bool = False
    normalize: bool = False


class Recipe(Body):
    processing: Options = Field(default_factory=Options)
    strategy: Literal["auto", "manual", "sequence", "mean"] = "auto"
    first: int = Field(default=1, ge=1)
    last: int | None = Field(default=None, ge=1)
    packet: int | None = Field(default=None, ge=1)


def axis(cfg):
    mid = cfg["length"] // 4
    guard = 1 if mid in (122, 58) else 0
    k = np.arange(-mid, mid + 1)
    k = k[abs(k) > guard]
    spacing = 78125 if mid == 122 else 312500
    center = cfg["primary_hz"] if cfg["ltf"] == "force_lltf" else cfg["center_hz"]
    return k, center + k * spacing


def decode(frames, cfg):
    k, _ = axis(cfg)
    if not frames:
        return np.empty((0, len(k)), np.complex64)
    size = cfg["length"]
    qi = np.frombuffer(b"".join(f.qi[:size] for f in frames), dtype="i1").reshape(
        len(frames), -1, 2
    )
    return (qi[:, :, 1] + np.complex64(1j) * qi[:, :, 0])[:, k + size // 4]


def trend(h, k):
    """Fit unwrapped phase over nonzero bins with the actual signed indices."""
    good = np.isfinite(h) & (abs(h) > 0)
    # Carry the previous angle over holes only for unwrap. Omit it from the fit.
    i = np.maximum.accumulate(np.where(good, np.arange(len(k)), 0), axis=1)
    phi = np.unwrap(np.angle(np.take_along_axis(h, i, axis=1)), axis=1)
    count = good.sum(axis=1)
    x = np.where(good, k, 0)
    y = np.where(good, phi, 0)
    mx = x.sum(axis=1) / count.clip(1)
    my = y.sum(axis=1) / count.clip(1)
    dx = np.where(good, x - mx[:, None], 0)
    coef = (dx * y).sum(axis=1) / (dx * dx).sum(axis=1).clip(1e-20)
    return count, coef, my, mx


def process(h, k, opts, factor=None, *, amplitude_floor=1):
    z = np.asarray(h, dtype=np.complex128).copy()
    require(len(z) > 0 and np.isfinite(z).all(), 422, "BAD_CFR", "缺少有效频响")
    rotation = np.zeros(len(z))
    centered = rotation.copy()
    slope = rotation.copy()
    gain = np.ones(len(z))
    if opts.align:
        dot = (z * z[0].conj()).sum(axis=1)
        require(
            np.all(abs(dot) > 1e-12),
            422,
            "BAD_REFERENCE",
            "与参考包的内积为零，请调整窗口",
        )
        rotation = np.angle(dot)
        z *= np.exp(-1j * rotation[:, None])
    if opts.slope or opts.align:
        n, a, my, mx = trend(z, k)
        require(np.all(n >= (2 if opts.slope else 1)), 422, "BAD_PHASE", "非零频点不足")
        if opts.slope:
            slope = a
            z *= np.exp(-1j * slope[:, None] * k)
        if opts.align:
            centered = my - slope * mx
            z *= np.exp(-1j * centered[:, None])
    if opts.template:
        require(
            factor is not None and len(factor) == len(k),
            422,
            "BAD_TEMPLATE",
            "模板不适用于该配置",
        )
        z *= factor
    if opts.normalize:
        gain = 10 ** np.median(np.log10(np.maximum(amplitude_floor, abs(z))), axis=1)
        z /= gain[:, None]
    return z.astype(np.complex64), {
        "rotation_rad": rotation.tolist(),
        "slope_rad": slope.tolist(),
        "center_rad": centered.tolist(),
        "divisor": gain.tolist(),
    }


def represent(data, recipe):
    """Choose one common event even when individual links prefer different packets."""
    n = len(next(iter(data.values())))
    require(
        n and all(len(v) == n for v in data.values()),
        422,
        "BAD_WINDOW",
        "事件窗口为空或长度不一致",
    )
    scores = {}
    refs = []
    if recipe.strategy == "manual":
        i = (recipe.packet or 0) - recipe.first
        require(0 <= i < n, 422, "BAD_PACKET", "指定包必须在窗口内")
        ids = [i]
    elif recipe.strategy == "auto":
        require(n >= 2, 422, "BAD_WINDOW", "自动选包至少需要两包")
        refs = np.linspace(0, n - 1, min(n, 256), dtype=int)
        for role, h in data.items():
            z = h.astype(np.complex128)
            norm = np.linalg.norm(z, axis=1)
            require(np.all(norm > 0), 422, "ZERO_ENERGY", "存在零能量包，请调整窗口")
            z /= norm[:, None]
            corr = abs(z @ z[refs].conj().T).clip(0, 1)
            corr[refs, np.arange(len(refs))] = np.nan
            scores[role] = np.nanmedian(corr, axis=1)
        joint = np.min(list(scores.values()), axis=0)
        ids = [int(np.flatnonzero(joint >= joint.max() - 1e-12)[0])]
    else:
        ids = list(range(n))
    mean = recipe.strategy == "mean"
    return {
        role: (
            np.mean(z, axis=0, keepdims=True, dtype=np.complex128).astype(np.complex64)
            if mean
            else z[ids]
        )
        for role, z in data.items()
    }, {
        "algorithm": VERSION,
        "indices": ids,
        "weights": [1 / n if mean else 1.0] * len(ids),
        "references": list(map(int, refs)),
        "scores": {r: v.tolist() for r, v in scores.items()},
    }


def summary(x):
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if not len(x):
        return None
    return {
        "median": float(np.median(x)),
        "p05": float(np.percentile(x, 5)),
        "std": float(np.std(x)),
        "min": float(x.min()),
        "max": float(x.max()),
    }


def quality(h, k, reference=None):
    z = h.astype(np.complex128)
    power = np.linalg.norm(z, axis=1)
    n = len(z)
    result = {"reference": None, "correlation": None, "reason": None, "curve": []}
    if n < 2 or z.shape[1] < 2:
        result["reason"] = "包数或有效频点不足"
        return result
    if (power == 0).any() or not np.isfinite(power).all():
        result["reason"] = "存在零能量或无效包"
        return result
    ref = (n - 1) // 2 if reference is None else reference
    corr = (abs((z * z[ref].conj()).sum(axis=1)) / (power * power[ref])).clip(0, 1)
    counts, a, _, _ = trend(z, k)
    return dict(
        result,
        reference=ref + 1,
        correlation=summary(corr),
        curve=corr.tolist(),
        norm_db=summary(20 * np.log10(power)),
        slope_deg=summary(np.rad2deg(a[counts >= 2])),
    )


def metrics(frames, cfg, reference=None):
    k, _ = axis(cfg)
    result = quality(decode(frames, cfg), k, reference)
    deltas = [(b.tx_us - a.tx_us) & 0xFFFFFFFF for a, b in pairwise(frames)]
    result.update(
        count=len(frames),
        span_us=sum(deltas),
        max_gap_us=max(deltas, default=None),
        rssi_dbm=summary([f.rssi for f in frames]),
        noise_dbm=summary(
            [
                f.noise_floor
                for f in frames
                if f.noise_floor is not None and -128 < f.noise_floor < -1
            ]
        ),
    )
    return result
