"""Exercise the Agent packager and a standalone installation without devices."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from csi_lab import __version__

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "pack_agent.py"


def run_python(directory, *args):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", *args],
        cwd=directory,
        check=False,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )


def test_agent_zip_and_isolated_startup(tmp_path):
    target = tmp_path / "采集节点.zip"
    result = run_python(tmp_path, SCRIPT, "--output", target)
    assert result.returncode == 0, result.stderr
    assert hashlib.sha256(target.read_bytes()).hexdigest() in result.stdout
    install = tmp_path / "isolated"
    expected = {
        f"csi_lab/{module}.py"
        for module in (
            "__init__",
            "agent",
            "hardware/__init__",
            "hardware/port_guard",
            "hardware/iq_mode",
            "hardware/protocol",
            "hardware/serial_io",
            "hardware/transport",
            "discovery",
            "board",
            "board_info",
            "capacity",
            "frames",
            "presence",
            "readout",
            "trial",
        )
    }
    with ZipFile(target) as package:
        assert sorted(package.namelist()) == sorted(expected | {"manifest.json"})
        manifest = json.loads(package.read("manifest.json"))
        assert manifest["version"] == __version__
        assert manifest["readout"] == "RANGE v3"
        assert manifest["sha256"].keys() == expected
        for name, checksum in manifest["sha256"].items():
            data = package.read(name)
            assert data == (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            assert hashlib.sha256(data).hexdigest() == checksum
        package.extractall(install)

    # A fresh interpreter must neither find the old modules nor touch devices.
    probe = """
import json
import sys
from pathlib import Path
from serial.tools import list_ports

import serial
import socket
def unexpected(*args, **kwargs):
    raise AssertionError("unexpected hardware probe during import or --help")
list_ports.comports = serial.Serial = socket.socket.connect = socket.socket.sendto = unexpected
root = Path.cwd()
sys.path.insert(0, str(root))
import csi_lab
from csi_lab import agent, capacity, readout

manifest = json.loads(Path("manifest.json").read_bytes())
assert csi_lab.__version__ == manifest["version"]
assert capacity.RANGE_PROTOCOL == 3
assert readout.Window(4, 1, 8, 1228, 2, 5, 7).command() == "READ3 1 4 7 2 5"
info = {"firmware": capacity.RANGE_FIRMWARE, "protocols": [3]}
assert capacity.range_issue(info) is None
assert capacity.range_issue({**info, "protocols": [1, 2, 3]})
sys.argv = ["csi_lab.agent", "--help"]
try:
    agent.main()
except SystemExit as exc:
    assert exc.code == 0
else:
    raise AssertionError("Agent did not exit after --help")
for name in manifest["sha256"]:
    module = name[:-3].replace("/", ".").removesuffix(".__init__")
    assert Path(sys.modules[module].__file__).resolve() == root / name
"""
    started = run_python(install, "-c", probe)
    assert started.returncode == 0, started.stderr
    assert all(
        flag in started.stdout for flag in ("--ids", "--all-boards", "--auto-paths")
    )


def test_agent_checkout_line_endings(tmp_path, monkeypatch):
    import pack_agent

    monkeypatch.setattr(pack_agent, "ROOT", tmp_path.resolve())
    for ending, name in ((b"\n", "lf"), (b"\r\n", "crlf")):
        for path in pack_agent.SOURCES:
            out = tmp_path / path
            out.parent.mkdir(exist_ok=True, parents=True)
            out.write_bytes(
                (ROOT / path)
                .read_bytes()
                .replace(b"\r\n", b"\n")
                .replace(b"\n", ending)
            )
        pack_agent.pack_agent(tmp_path / (name + ".zip"))
    assert (tmp_path / "lf.zip").read_bytes() == (tmp_path / "crlf.zip").read_bytes()


def test_agent_packaging_requires_new_path(tmp_path):
    assert run_python(tmp_path, SCRIPT).returncode != 0
    assert not list(tmp_path.iterdir())
    target = tmp_path / "existing.zip"
    target.write_bytes(b"keep")
    result = run_python(tmp_path, SCRIPT, "--output", target)
    assert result.returncode != 0 and "拒绝覆盖" in result.stderr
    assert target.read_bytes() == b"keep"
