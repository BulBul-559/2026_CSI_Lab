"""Signed frequencies, Q/I decoding and fixed HE20 references."""

import numpy as np


def guard_width(mid):
    """Half-width of the unused center, excluding the DC slot itself."""
    return 1 if mid in (58, 122) else 0


def active_indices(mid):
    k = np.arange(-mid, mid + 1)
    return k[abs(k) > guard_width(mid)]


HE20_TONES = active_indices(122)
HE20_TONES.flags.writeable = False


def decode_qi(rows, count):
    """Decode the full grid. Firmware writes signed Q first, then signed I."""
    pairs = np.frombuffer(b"".join(rows), dtype="i1").reshape(count, -1, 2)
    return pairs[:, :, 1] + np.complex64(1j) * pairs[:, :, 0]


def load_template(path):
    """Validate a reference CSV stream or path and return immutable full-grid rotations."""
    k, x, deg, re, im = np.loadtxt(path, delimiter=",", skiprows=1).T
    tones = HE20_TONES
    if (
        not np.array_equal(k, tones)
        or not np.allclose(x, k / 128)
        or not np.all(np.abs(deg) < 180)
    ):
        raise ValueError("模板频点或相位无效")
    rotation = np.exp(-1j * np.deg2rad(deg))
    if not np.allclose(rotation, re + 1j * im, atol=1e-7):
        raise ValueError("模板复数系数无效")
    factor = np.ones(245, np.complex64)
    factor[tones + 122] = rotation
    factor.flags.writeable = False
    return factor
