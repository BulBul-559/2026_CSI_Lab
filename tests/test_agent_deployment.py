"""Exercise the MiniHost verifier, then both PS entry points with a fake task."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import venv
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest

import AgentBundle

ROOT = Path(__file__).resolve().parents[1]


def bundle(folder, version="A", *, extra=None, defect=None):
    files = {"csi_lab/__init__.py": b""}
    if version == "L":
        files.update({name: b"" for name in AgentBundle.LEGACY})
        transport = "transport"
    else:
        files["csi_lab/discovery.py"] = b""
        for module in ("__init__", "protocol", "serial_io"):
            files[f"csi_lab/hardware/{module}.py"] = b""
        transport = "csi_lab.hardware.transport"
    files[transport.replace(".", "/") + ".py"] = f"BUILD = {version!r}".encode()
    # A CLI heartbeat surrogate that never opens a socket or device.
    files["csi_lab/agent.py"] = f"""from {transport} import BUILD
import sys
from types import SimpleNamespace
RANGE_PROTOCOL = 3
__version__ = BUILD
def parse_args():
    assert '--all-boards' in sys.argv
    if BUILD != 'L':
        assert '--auto-paths' in sys.argv and 'discover' in sys.argv
    return SimpleNamespace(ids=[0,1])
if __name__ == '__main__':
    parse_args()
    print('heartbeat-' + BUILD)
""".encode()
    files.update(extra or {})
    manifest = {
        "version": version,
        "readout": "RANGE v3",
        "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
    }
    if defect == "unlisted":
        files["csi_lab/other.py"] = b""
    if defect == "incomplete":
        del files["csi_lab/agent.py"]
    if defect == "digest":
        files["csi_lab/agent.py"] = b"# changed"
    if defect == "protocol":
        manifest["readout"] = "RANGE v2"
    files["manifest.json"] = json.dumps(manifest).encode()
    archive = folder / f"{version}.zip"
    with ZipFile(archive, "w") as z:
        for name, data in files.items():
            info = ZipInfo(name)
            if defect == "link" and name == "csi_lab/agent.py":
                info.external_attr = stat.S_IFLNK << 16
            z.writestr(info, data)
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


def release(base, digest):
    return base / ("agent-" + digest[:16])


@pytest.mark.parametrize(
    "name",
    [
        "csi_lab/../other.py",
        "C:/malformed.py",
        "/rooted.py",
        r"csi_lab\hardware\extra.py",
        "csi_lab/agent.py:alias",
        "csi_lab/aux.py",
        "csi_lab/Agent.py",
        "csi_lab/Hardware/add.py",
        "hub.pem",
        "main/ether_key.h",
    ],
)
def test_invalid_zip_paths_never_extracted(tmp_path, name):
    path, digest = bundle(tmp_path, extra={name: b""})
    target = release(tmp_path, digest)
    with pytest.raises(ValueError):
        AgentBundle.validate("install", path, digest, target)
    assert not target.exists()


@pytest.mark.parametrize(
    "defect", ["unlisted", "incomplete", "digest", "protocol", "link", "zip"]
)
def test_bad_package_never_extracted(tmp_path, defect):
    path, digest = bundle(tmp_path, defect=defect)
    if defect == "zip":
        path.write_bytes(b"unexpected")
    target = release(tmp_path, digest)
    with pytest.raises(ValueError):
        AgentBundle.validate("install", path, digest, target)
    assert not target.exists()


@pytest.mark.parametrize(
    "defect", ["missing", "changed", "extra", "empty", "hardlink", "link"]
)
def test_install_and_rollback_reject_damaged_tree(tmp_path, defect, monkeypatch):
    path, digest = bundle(tmp_path)
    root = release(tmp_path, digest)
    AgentBundle.validate("install", path, digest, root)
    AgentBundle.validate("verify", path, digest, root)
    folder = root / "csi_lab" / "hardware"
    src = folder / "transport.py"
    if defect == "missing":
        src.rename(tmp_path / "held.py")
    elif defect == "changed":
        src.write_bytes(b"changed")
    elif defect == "extra":
        (folder / "extra.py").touch()
    elif defect == "empty":
        (folder / "extra").mkdir()
    else:
        held = tmp_path / "held"
        assert folder.resolve().is_relative_to(tmp_path.resolve())
        assert held.resolve().is_relative_to(tmp_path.resolve())
        try:
            if defect == "hardlink":
                os.link(src, held)
            else:
                folder.rename(held)
                if sys.platform == "win32":
                    import _winapi

                    _winapi.CreateJunction(str(held), str(folder))
                else:
                    folder.symlink_to(held, target_is_directory=True)
        except PermissionError:
            # Restricted Windows jobs can disallow creating links. Simulate
            # only the relevant OS attributes against an otherwise valid tree.
            # CreateJunction may already have made an empty directory. Don't
            # follow or try to repair the failed operation in that tree.
            root = release(tmp_path / "fresh", digest)
            root.parent.mkdir()
            AgentBundle.validate("install", path, digest, root)
            AgentBundle.validate("verify", path, digest, root)
            folder = root / "csi_lab" / "hardware"
            src = folder / "transport.py"
            original = Path.lstat

            def linked(entry):
                info = original(entry)
                if entry != (folder if defect == "link" else src):
                    return info
                return SimpleNamespace(
                    st_mode=info.st_mode,
                    st_nlink=2 if defect == "hardlink" else 1,
                    st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
                    if defect == "link"
                    else 0,
                )

            monkeypatch.setattr(Path, "lstat", linked)
    for mode in ("install", "verify"):
        with pytest.raises(ValueError):
            AgentBundle.validate(mode, path, digest, root)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows deployment only")
@pytest.mark.parametrize("nested", [False, True], ids=["L-A-L", "L-A-B-A"])
def test_windows_upgrade_and_rollback(tmp_path, nested):
    base = tmp_path / "CSI-Lab-MiniHost"
    runtime = base / "runtime"
    venv.EnvBuilder(with_pip=False).create(str(runtime))
    shutil.copyfile(runtime / "Scripts/python.exe", runtime / "python.exe")
    # No real certificate, user credentials or live installation are needed.
    registration = {
        "name": "MiniHost",
        "token": "test",
        "url": "https://example.invalid:8781",
    }
    (base / "node-credentials.json").write_text(json.dumps(registration), "ascii")
    (base / "hub.pem").write_text(
        "-----BEGIN CERTIFICATE-----\nVGVzdA==\n-----END CERTIFICATE-----\n", "ascii"
    )
    history = base / "previous-20000101-000000-000"
    history.mkdir()
    for version in ("L", "A", "B"):
        path, digest = bundle(tmp_path, version)
        if version == "L":
            AgentBundle.validate("install", path, digest, release(base, digest))
            shutil.copyfile(path, history / "agent.zip")
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            ROOT / "tests/agent_deployment.ps1",
            "-Sandbox",
            tmp_path,
            "-Previous",
            "A" if nested else "L",
        ],
        check=False,
        env={**os.environ, "ProgramData": str(tmp_path)},
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout.decode("utf8", "replace")
    assert b"Deployment rehearsal passed" in result.stdout
