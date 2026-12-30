"""Release input checks. Only use synthetic Git trees, never live credentials."""

import io
import json
import subprocess
from zipfile import ZipFile

import pack_source
import pytest


def test_firmware_sources_are_explicit_release_inputs():
    for folder in ("dual", "iq_blocks", "iq_stream"):
        directory = pack_source.ROOT / "firmware" / folder
        files = {
            p.relative_to(pack_source.ROOT).as_posix()
            for p in directory.iterdir()
            if p.suffix in {".h", ".c", ".inc", ".csv"}
        }
        assert files and files <= pack_source.REQUIRED


@pytest.mark.parametrize(
    "name",
    [
        "main/lab_keys.h",
        "main/ether_key.h",
        "runtime/hub.pem",
        "lab-data/objects/aa/object",
        "lab-backups/restore/lab.sqlite",
        "station-data/capture.py",
        "web/src/credentials.ts",
        "web/dist/index.html",
        "node-credentials.json",
        "docs/result_000.h5",
        "rooms/scene.glb",
        "tests/private_key.py",
        "docs/pairs.csv",
        "docs/research/model.h5",
        "docs/archive/credentials.md",
        "csi_lab/hardware/local/ports.py",
        "csi_lab/hardware/lab_keys.h",
        "experiments/analysis/private-key.py",
        "tools/release/extra.ps1",
        "tools/acceptance/matlab/response.json",
        "tools/acceptance/matlab/local.m",
        "web/src/../local.ts",
    ],
)
def test_unapproved_files_stop_export(name):
    with pytest.raises(ValueError, match="源码范围"):
        pack_source.paths(f"100644 blob 123\t{name}\0".encode())


@pytest.mark.parametrize(
    "name",
    [
        "csi_lab/hardware/protocol.py",
        "csi_lab/signal/waveform.py",
        "docs/design/系统总体架构设计.md",
        "tools/release/pack_source.py",
        "pytest.ini",
        "tools/acceptance/matlab/iq_lab_he_decode.m",
        "tools/acceptance/iq_pair_view.html",
        "tools/acceptance/iq_frame_view.html",
        "firmware/dual/iq_rx_s31.h",
        "firmware/dual/mode_bench.c",
        "firmware/iq_blocks/s31_blocks.inc",
        "firmware/iq_stream/s31_pump.inc",
        "experiments/analysis/thermal_report.py",
    ],
)
def test_allowed_subpackages(name):
    assert pack_source.paths(f"100644 blob 123\t{name}\0".encode()) == {name}


def test_source_rejects_links_and_windows_collisions():
    with pytest.raises(ValueError, match="链接"):
        pack_source.paths(b"120000 blob 123\tcsi_lab/agent.py\0")
    with pytest.raises(ValueError, match="冲突"):
        pack_source.paths(
            b"100644 blob 123\tREADME.md\0" + b"100644 blob 234\tReadme.md\0"
        )


def test_versions_from_shipped_files():
    fields = {
        "csi_lab/__init__.py": '__version__="0.7.0"',
        "web/package.json": '{"version":"0.7.0"}',
        "web/package-lock.json": json.dumps(
            {"version": "0.7.0", "packages": {"": {"version": "0.7.0"}}}
        ),
        "csi_lab/capacity.py": 'RANGE_FIRMWARE="0.5.0"\nDUAL_CSI_FIRMWARE="0.6.0"\nRANGE_PROTOCOL=3',
        "main/board_info.h": '#ifdef LAB_CSI_IMAGE\n"@CAP 1 %d 0.6.0 "\n#else\n"@CAP 1 %d 0.5.0 "\n#endif\n"%llu %d %u %d 4 %d %x %s %d"',
        "main/readout.h": ".version=3,",
        "csi_lab/migrations/001_schema.sql": "",
    }

    def read(**override):
        data = io.BytesIO()
        with ZipFile(data, "w") as z:
            for k, v in (fields | override).items():
                z.writestr(k, v)
        with ZipFile(data) as z:
            return pack_source.versions(z)

    assert read() == {
        "app": "0.7.0",
        "schema": 1,
        "firmware": "0.5.0",
        "dual_csi_firmware": "0.6.0",
        "range": 3,
    }
    for key, replacement in [
        ("main/board_info.h", fields["main/board_info.h"].replace("0.6.0", "0.5.0")),
        (
            "csi_lab/capacity.py",
            fields["csi_lab/capacity.py"].replace("0.6.0", "0.7.0"),
        ),
        ("web/package.json", '{"version":"0.6.0"}'),
        ("main/board_info.h", fields["main/board_info.h"].replace(" 4 ", " 7 ")),
        ("main/readout.h", ".version=2,"),
        ("csi_lab/migrations/003_extra.sql", ""),
    ]:
        with pytest.raises(ValueError):
            read(**{key: replacement})


def test_export_only_reads_pinned_commit(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(pack_source, "ROOT", root.resolve())

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )

    git("init", "--template=")
    (root / ".gitattributes").write_bytes(b"web/** text=auto eol=lf\n")
    (root / "web/src").mkdir(parents=True)
    path = root / "web/src/main.ts"
    path.write_bytes(b"// committed\n")
    git("add", ".")
    git("commit", "-m", "input")
    monkeypatch.setattr(pack_source, "REQUIRED", {"web/src/main.ts"})
    monkeypatch.setattr(pack_source, "versions", lambda z: {})
    path.write_bytes(b"// local edits\n")
    (root / "lab.sqlite").write_bytes(b"sample")
    package = tmp_path / "source.zip"
    report = pack_source.pack(package)
    with ZipFile(package) as z:
        assert z.read("web/src/main.ts") == b"// committed\n"
        assert "lab.sqlite" not in z.namelist()
        assert z.comment.decode() == report["commit"]
    with pytest.raises(FileExistsError):
        pack_source.pack(package)
    git("add", "lab.sqlite")
    git("commit", "-m", "unexpected data")
    target = tmp_path / "unexpected.zip"
    with pytest.raises(ValueError, match="lab.sqlite"):
        pack_source.pack(target)
    assert not target.exists()
