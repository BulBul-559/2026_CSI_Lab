"""Contract between raw CSI, the plot grid and active-tone publication."""

import itertools
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from csi_lab import calibration, plots, processing, radio
from csi_lab.frames import Frame
from csi_lab.http import Problem
from csi_lab.signal import processing as core
from csi_lab.signal.waveform import LabFrame, cfr


def test_isolated_imports(tmp_path):
    # Start with a clean interpreter and a cwd without CSV files. Block the
    # early monitors even when pytest is running in a full source checkout.
    root = Path(__file__).resolve().parents[1]
    script = """
import sys
sys.path.insert(0, sys.argv[1])
for name in ("viewer", "spatial", "multi_view"):
    sys.modules[name] = None
from csi_lab.signal import processing, spectrum, waveform
for name in ("serial", "sqlite3", "fastapi", "h5py", "csi_lab.http", "csi_lab.store"):
    assert name not in sys.modules, name
from csi_lab import app, views, calibration, plots
assert plots.page.is_file()
for family in ("s31", "c5"):
    factor, error = calibration.load(family)
    assert not error and factor.shape == (245,) and not factor.flags.writeable
"""
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(root)],
        check=True,
        cwd=tmp_path,
    )


@pytest.mark.parametrize("width,guard", [(53, 0), (57, 0), (117, 1), (245, 1)])
def test_plot_and_archive_decode_same_signed_qi(width, guard):
    cfg = {"length": 2 * width, "center_hz": 2462000000, "ltf": "auto"}
    raw = bytes([128, 127, 8, 251]) + bytes([255, 3]) * (width - 2)
    frame = Frame(0, 1, 0, 0, None, 4, 11, 0, 0, -41, -92, raw + b"\0\0")
    plot = LabFrame(1, 0, 0, 0, -41, 0, raw, -92)
    grid = cfr([plot, plot._replace(invalid=1)])
    indices, _ = processing.axis(cfg)
    active = np.flatnonzero(np.isfinite(grid[0]))
    assert len(active) == width - 1 - 2 * guard
    np.testing.assert_array_equal(indices, active - width // 2)
    np.testing.assert_array_equal(grid[0, :3], [127 - 128j, -5 + 8j, 3 - 1j])
    assert np.isnan(grid[1, :2]).all()
    np.testing.assert_array_equal(grid[0, 2:], grid[1, 2:])
    np.testing.assert_array_equal(grid[:1, active], processing.decode([frame], cfg))


@pytest.mark.parametrize("flags", list(itertools.product([False, True], repeat=4)))
def test_composed_processing_does_not_mutate_source(flags):
    align, slope, template, normalize = flags
    k = calibration.K
    phases = np.array([0.0, 0.7, -0.85])[:, None]
    gains = np.array([8, 12, 15])[:, None]
    source = gains * np.exp(1j * (phases + 0.01 * k))
    original = source.copy()
    factor = calibration.checked()[k + 122]
    opts = processing.Options(
        align=align, slope=slope, template=template, normalize=normalize
    )
    result, _ = processing.process(source, k, opts, factor)
    expected = (1 if normalize else gains) * np.exp(
        1j * (phases * (not align) + 0.01 * k * (not slope))
    )
    if template:
        expected *= factor
    np.testing.assert_array_equal(source, original)
    np.testing.assert_allclose(result.real, expected.real, rtol=1e-6, atol=1e-6)
    np.testing.assert_allclose(result.imag, expected.imag, rtol=1e-6, atol=1e-6)


def test_invalid_inputs_keep_http_contract():
    h = np.ones((2, 2))
    k = np.array([-1, 1])
    for name, args, code in [
        ("process", (h, k, processing.Options(template=True)), "BAD_TEMPLATE"),
        ("represent", ({"A": h}, processing.Recipe(strategy="manual")), "BAD_PACKET"),
    ]:
        with pytest.raises(core.SignalError) as pure:
            getattr(core, name)(*args)
        with pytest.raises(Problem) as adapted:
            getattr(processing, name)(*args)
        assert adapted.value.status == 422
        assert adapted.value.error["code"] == pure.value.code == code
        assert adapted.value.error["message"] == str(pure.value)


@pytest.mark.parametrize("tx", [0, 1, 2])
def test_100_packet_replay_and_template_selection(tx, monkeypatch, tmp_path):
    cfg = radio.physical(radio.Option(channel=11, mode_id=4))
    roles = {"A": 0, "B": 1} if tx == 2 else {"A": 1 - tx}
    devices = {"tx": {"firmware_id": tx, "port": "Tx"}}
    data = {}
    for role, rx in roles.items():
        devices[role] = {"firmware_id": rx, "port": role, "path": "usb"}
        frames = [
            Frame(i, i, i * 10000, 0, None, 4, 11, 0, 0, -40, -90, bytes([3, 4]) * 245)
            for i in range(100)
        ]
        data[role] = (frames, frames[0], 0, False)
    session = {"config": cfg, "devices": devices}
    query = {"axis": ["packet"], "window": ["all"], "template": ["1"], "spatial": ["1"]}

    def replay():
        meta, pixels = plots.draw(session, data, query, True).body.split(b"\n", 1)
        assert len(pixels) == 100 * 245 * 2 * len(roles)
        return json.loads(meta)

    meta = replay()
    assert meta["rows"] == 100
    assert meta["receivers"][0]["packetRows"][0][0] == 99
    assert meta["templateOn"]
    assert meta["templateName"] == calibration.NAMES["s31" if tx == 2 else "c5"]
    if tx == 2:
        assert meta["spatial"]["seq"] == list(range(100))
    else:
        broken = tmp_path / "damaged.csv"
        broken.write_text("k,x,deg,re,im\n-122,0,0,0,0\n")
        monkeypatch.setattr(calibration, "PAIR_FILE", broken)
        bad = replay()
        assert not bad["templateOn"] and broken.name in bad["templateReason"]
