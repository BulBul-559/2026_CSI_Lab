"""Offline IQ8 snapshots. All frequency coordinates are relative to the tuning frequency."""

import hashlib
import itertools
import zlib

import numpy as np

MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
_WAVE_POINTS = 768
_TIME_BINS = 128
_FFT_SIZE = 256
_FULL_SCALE = 128.0


def decode_iq8(raw: bytes, order: str) -> np.ndarray:
    """Return a signed N×2 view in I, Q order. Original bytes are never reordered on disk."""
    if order not in ("IQ", "QI"):
        raise ValueError("请选择 IQ 或 QI 分量顺序")
    if not raw or len(raw) % 2 or len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError("IQ8 短段须包含完整样本对，且不超过 32 MiB")
    pairs = np.frombuffer(raw, dtype=np.int8).reshape(-1, 2)
    return pairs if order == "IQ" else pairs[:, ::-1]


def _db(power):
    return 10 * np.log10(np.maximum(power, 1e-12))


def _waveform(pairs: np.ndarray, rate_hz: int) -> tuple[dict, dict]:
    # Min/max envelopes retain one-sample excursions even for a full S31 snapshot.
    count = len(pairs)
    starts = np.arange(min(count, _WAVE_POINTS)) * count // min(count, _WAVE_POINTS)
    stops = np.append(starts[1:], count)
    lows = np.minimum.reduceat(pairs, starts, axis=0)
    highs = np.maximum.reduceat(pairs, starts, axis=0)
    waveform = {
        "time_ms": (starts * 1000 / rate_hz).tolist(),
        "i_min": lows[:, 0].tolist(),
        "i_max": highs[:, 0].tolist(),
        "q_min": lows[:, 1].tolist(),
        "q_max": highs[:, 1].tolist(),
    }

    # Bound the size of temporary float arrays independently of capture length.
    sums = np.zeros(2)
    energies = np.zeros((len(starts), 2))
    clipped = 0
    for i, (first, end) in enumerate(zip(starts, stops, strict=True)):
        section = pairs[first:end].astype(np.float64)
        sums += section.sum(axis=0)
        energies[i] = np.einsum("ij,ij->j", section, section)
        clipped += int(
            np.count_nonzero(((section == -128) | (section == 127)).any(axis=1))
        )
    mean = sums / count
    power = energies.sum(axis=0) / count
    clip_ratio = clipped / count
    imbalance = float(_db(power[0]) - _db(power[1]))
    warnings = []
    if clip_ratio >= 0.001:
        warnings.append("削顶样本对占比达到 0.1%")
    if np.any(np.abs(mean) > 0.1 * _FULL_SCALE):
        warnings.append("直流偏置超过满量程的 10%")
    if abs(imbalance) >= 6:
        warnings.append("I/Q 能量差达到 6 dB")
    if np.all(lows == lows[0]) and np.all(highs == lows[0]):
        warnings.append("整段为常量，请核对是否为预期静默")

    # Approximate locations are envelope bins, never fabricated packet numbers.
    window_db = _db(energies.sum(axis=1) / (stops - starts) / _FULL_SCALE**2)
    jumps = np.flatnonzero(np.abs(np.diff(window_db)) >= 12) + 1
    jumps = jumps[(stops - starts)[jumps] >= 64]
    if jumps.size:
        warnings.append("相邻时间窗功率变化达到 12 dB")
    quality = {
        "algorithm": "iq8-screen/1",
        "clip_ratio": clip_ratio,
        "clipped_pairs": clipped,
        "dc_i": float(mean[0]),
        "dc_q": float(mean[1]),
        "i_rms": float(np.sqrt(power[0])),
        "q_rms": float(np.sqrt(power[1])),
        "rms_dbfs": float(_db(power.sum() / _FULL_SCALE**2)),
        "imbalance_db": imbalance,
        "warnings": warnings,
        "power_jump_ranges": np.column_stack((starts[jumps], stops[jumps])).tolist(),
    }
    return waveform, quality


def snapshot_quality(raw: bytes, rate_hz: int, order: str) -> dict:
    """Use the same advisory thresholds for a standalone H5 and an online preview."""
    return _waveform(decode_iq8(raw, order), rate_hz)[1]


def _spectra(pairs: np.ndarray, rate_hz: int) -> tuple[dict, dict]:
    # Half-overlap, with the final window anchored to the recorded end. Use a
    # single shorter FFT for short clips, never invent samples to fill a window.
    n = min(_FFT_SIZE, len(pairs))
    hop = max(1, n // 2)
    starts = np.arange(0, len(pairs) - n + 1, hop)
    if starts[-1] != len(pairs) - n:
        starts = np.append(starts, len(pairs) - n)
    groups = min(_TIME_BINS, len(starts))
    edges = np.arange(groups + 1) * len(starts) // groups
    # Trim the two zero endpoints so even a single sample at a boundary contributes.
    window = np.hanning(n + 2)[1:-1]
    window = (window / (window.sum() * _FULL_SCALE)).astype(np.float32)
    power_sum = np.zeros(n)
    peaks = np.zeros((groups, n))
    centers = np.zeros(groups)
    for row, (a, b) in enumerate(itertools.pairwise(edges)):
        frames = pairs[starts[a:b, None] + np.arange(n)]
        iq = frames[:, :, 0].astype(np.complex64)
        iq.imag = frames[:, :, 1]
        power = np.abs(np.fft.fft(iq * window)) ** 2
        power_sum += power.sum(axis=0, dtype=np.float64)
        peaks[row] = power.max(axis=0)
        centers[row] = (starts[a] + starts[b - 1] + n - 1) * 500 / rate_hz
    freq = np.fft.fftshift(np.fft.fftfreq(n, 1 / rate_hz)).tolist()
    spectrum = {
        "freq_hz": freq,
        "dbfs": _db(np.fft.fftshift(power_sum / len(starts))).round(3).tolist(),
    }
    stft = {
        "freq_hz": freq,
        "time_ms": centers.tolist(),
        "dbfs": _db(np.fft.fftshift(peaks, axes=1)).round(3).tolist(),
        "nfft": n,
        "hop": hop,
        "window": "hann-interior",
        "aggregation": "max",
    }
    return spectrum, stft


def preview(raw: bytes, rate_hz: int, order: str) -> dict:
    """JSON-safe short-segment preview. Order is the caller's interpretation, not calibration."""
    if type(rate_hz) is not int or not 0 < rate_hz <= 1_000_000_000:
        raise ValueError("采样率须为 1 到 10⁹ Sa/s 的整数")
    pairs = decode_iq8(raw, order)
    waveform, quality = _waveform(pairs, rate_hz)
    spectrum, stft = _spectra(pairs, rate_hz)
    return {
        "sample_count": len(pairs),
        "rate_hz": rate_hz,
        "order": order,
        "duration_ms": len(pairs) * 1000 / rate_hz,
        "crc32": f"{zlib.crc32(raw):08x}",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "waveform": waveform,
        "quality": quality,
        "spectrum": spectrum,
        "stft": stft,
    }
