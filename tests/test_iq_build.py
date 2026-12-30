"""No ESP hardware or ESP-IDF required for the IQ-100 regression checks."""

import hashlib
import json
import struct
from zipfile import ZipFile

import pytest

from tools.acceptance import iq_build as iq


def _image(target, skip=None):
    app = bytearray(176)
    app[0], app[12], app[23] = 0xE9, iq.CHIP_IDS[target], 1
    app[32:36] = bytes.fromhex("3254cdab")
    name = iq.TARGETS[target][1].encode()
    app[80 : 80 + len(name)] = name
    app[144:148] = b"v6.1"
    app.extend(b"\x00".join(s.encode() for s in iq.COMMANDS[target] if s != skip))
    return app + hashlib.sha256(app).digest()


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_chip_sdk_and_commands_required(target):
    app = _image(target)
    info = iq.image_info(target, app)
    assert not info["matches_history"]
    assert info["bytes"] == len(app)
    with pytest.raises(ValueError, match="markers"):
        iq.image_info(target, _image(target, iq.COMMANDS[target][2]))
    with pytest.raises(ValueError, match="chip"):
        iq.image_info(target, _image("s31" if target == "c5" else "c5"))
    app[-5] ^= 1
    with pytest.raises(ValueError, match="digest"):
        iq.image_info(target, app)


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_sdkconfig_and_link_rules(target):
    sdk = {
        "IDF_TARGET": "esp32" + target,
        "COMPILER_OPTIMIZATION_PERF": True,
        "ESP_PHY_DEBUG": True,
        "ESP_PHY_ENABLE_CERT_TEST": True,
        "ESPTOOLPY_FLASHFREQ": "80m",
        "SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY": False,
        "FREERTOS_HZ": 1000,
        **iq.CONFIG[target],
    }
    ninja = "\n".join(iq.REQUIRED_INPUTS[target])
    assert iq.check_config(target, sdk, ninja) == sdk
    with pytest.raises(ValueError, match="inputs missing"):
        iq.check_config(target, sdk, ninja.replace(iq.REQUIRED_INPUTS[target][0], ""))
    with pytest.raises(ValueError, match="SPIRAM_SPEED"):
        iq.check_config(target, {**sdk, "SPIRAM_SPEED": 40}, ninja)


def test_historical_layout_and_dump_bank_gate():
    entry = struct.pack("<HBBII20x", 0x50AA, 0, 0, 0x10000, 0x100000)
    symbols = (
        "0x40810000 _iram_end = .\n0x40818000 _data_end = .\n0x4081ffe0 _bss_end = ."
    )
    symbols += "\nlp_ram_seg 0x50000000 0x00003fe8 rw\n0x50003ef4 _rtc_noinit_end = ."
    memory = iq.memory_limits("c5", entry, 999904, symbols)
    assert memory["app_free_bytes"] == 48672
    assert memory["bss_to_rf_bank_bytes"] == 32
    assert memory["rtc_noinit_to_lp_end_bytes"] == 244
    with pytest.raises(ValueError, match="overflowed by 620"):
        iq.memory_limits("c5", entry, 999904, symbols.replace("50003ef4", "50004254"))
    with pytest.raises(ValueError, match="_bss_end"):
        iq.memory_limits("c5", entry, 999904, symbols.replace("4081ffe0", "40820010"))
    with pytest.raises(ValueError, match="factory"):
        iq.memory_limits("s31", entry, 0x100001, "")
    with pytest.raises(ValueError, match="factory"):
        iq.memory_limits("s31", entry + entry, 5000, "")


def _pack(path, source, contents):
    with ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps({"files": source}))
        for name, data in contents.items():
            z.writestr(name, data)


def test_restore_verifies_pinned_tree_before_extracting(tmp_path, monkeypatch):
    source = {"snapshot/app.c": iq.digest(b"original")}
    archive = tmp_path / "source.zip"
    work = tmp_path / "src"
    _pack(archive, source, {"snapshot/app.c": b"original"})
    with pytest.raises(ValueError, match="Unexpected source"):
        iq.restore(archive, work)
    monkeypatch.setattr(iq, "TREE_SHA256", iq.digest(json.dumps(source).encode()))
    _pack(archive, source, {"snapshot/app.c": b"patched"})
    with pytest.raises(ValueError, match="Digest mismatch"):
        iq.restore(archive, work)
    _pack(archive, source, {"snapshot/app.c": b"original", "../app.c": b"extra"})
    with pytest.raises(ValueError, match="Unlisted"):
        iq.restore(archive, work)
    assert not work.exists() and not (tmp_path / "app.c").exists()
    _pack(archive, source, {"snapshot/app.c": b"original"})
    iq.restore(archive, work)
    assert (work / "snapshot/app.c").read_bytes() == b"original"
    with pytest.raises(FileExistsError):
        iq.restore(archive, work)


def test_offline_material_when_available(tmp_path):
    if not (iq.DEMO / "espsoup_iq/source.zip").exists():
        pytest.skip("Original experiments live outside the CSI Lab repository")
    iq.seal(iq.DEMO, tmp_path)
    path = tmp_path / "sources.zip"
    first = path.read_bytes()
    iq.seal(iq.DEMO, tmp_path)
    assert path.read_bytes() == first
    work = tmp_path / "src"
    iq.restore(path, work)
    manifest = json.loads((work / "manifest.json").read_bytes())
    assert len(manifest["original_sha256"]) == 6
    assert all(
        (work / prefix / "LICENSE").is_file() for _, _, prefix in iq.UPSTREAM.values()
    )
    assert (work / iq.SOUP / "NOTICE").is_file()
    for name in ("espsoup_iq8/iq8_chain.h", "espsoup_iq8/iq8_probe.h"):
        assert (work / "baseline" / name).read_bytes() == (iq.DEMO / name).read_bytes()
        assert b"iq8_chain_rtc_jobs" not in (work / name).read_bytes()
    probe = (work / "espsoup_iq8/iq8_probe.h").read_bytes()
    assert (
        b'if (options & IQ8_CHAIN_RTC_PLAN) { reply("ERR iq8_chain_rtc_plan\\n"); return; }'
        in probe
    )
    assert b"IQ8CHAINLONG %u %u %u %u %c" in probe
    assert 1797 & 16 == 0
    assert not list(work.rglob("*.bin"))
    assert not list(work.rglob("sdkconfig"))
    for target, (folder, _, _) in iq.TARGETS.items():
        command = manifest["rebuild"]["apps"][target]
        assert command["cwd"] == folder
        assert command["argv"][-1] == "build"
        assert (work / folder / "main/CMakeLists.txt").is_file()
    assert "-DC5_IQ8_REVERSE=ON" in manifest["rebuild"]["apps"]["c5"]["argv"]
    assert "-DC5_IQ8_DEMO=ON" in manifest["rebuild"]["apps"]["c5"]["argv"]


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_isolated_compile_only(target, tmp_path, monkeypatch):
    monkeypatch.setenv("IDF_PATH", str(tmp_path / "idf"))
    monkeypatch.delenv("IDF_PY_BUILD_JOBS", raising=False)
    monkeypatch.setattr(iq, "check_idf", lambda root: None)
    monkeypatch.setattr(iq, "restore", lambda path, dest: dest.mkdir())
    runs = []
    monkeypatch.setattr(iq, "report", lambda name, out, run: runs.append(run))

    class Compiler:
        pid = 1

        def __init__(self, cmd, *, cwd, env, stdout, stderr):
            assert cmd[-1] == "build"
            assert "-DIDF_TARGET=esp32" + target in cmd
            assert ("-DC5_IQ8_REVERSE=ON" in cmd) == (target == "c5")
            assert not {"flash", "erase_flash", "monitor"}.intersection(cmd)
            assert env["IDF_COMPONENT_MANAGER"] == "0"
            assert env["IDF_PY_BUILD_JOBS"] == "4"
            assert cwd.is_relative_to(tmp_path / "work")
            assert cwd.is_relative_to(env["GIT_CEILING_DIRECTORIES"])

        def wait(self):
            return 0

    monkeypatch.setattr(iq.subprocess, "Popen", Compiler)
    for _ in range(2):
        iq.build(target, tmp_path, tmp_path / "work")
    assert len(set(runs)) == 2
