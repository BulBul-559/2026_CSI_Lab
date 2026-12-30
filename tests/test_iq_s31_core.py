"""S31 quiet CSI→standard IQ. Local stubs, no board, secrets, IDF or network."""

import hashlib
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from test_iq_air_window_native import _compile
from test_iq_dual_build import _config, _image, _table
from test_iq_install import Memory

from csi_lab.board_info import parse_info
from tools.acceptance import iq_build_s31_core as core
from tools.acceptance import iq_dual_build as dual
from tools.acceptance import iq_install as install


def csi_image():
    data = _image("s31", "csi")[:-32] + b"\0" + core.MARKER.encode()
    return data + hashlib.sha256(data).digest()


@pytest.fixture
def ordinary_iq(monkeypatch):
    data = _image("s31", "iq")
    monkeypatch.setattr(core, "IQ_SHA256", install.digest(data))
    return data


@pytest.fixture
def reports(tmp_path, monkeypatch, ordinary_iq):
    root = tmp_path / "fixture"
    (root / "main").mkdir(parents=True)
    for name in ("CMakeLists.txt", "sdkconfig.defaults", "sdkconfig.defaults.esp32s31"):
        (root / name).write_bytes(b"fixture")
    for name in dual.CSI_SOURCES:
        if name in ("CMakeLists.txt", "modes.c", "control.h"):
            shutil.copyfile(dual.ROOT / "main" / name, root / "main" / name)
        else:
            (root / "main" / name).write_bytes(b"dummy")
    monkeypatch.setattr(dual, "ROOT", root)
    source, flags = dual.stage(tmp_path / "run", "s31", "csi", s31_core_reset=True)
    assert flags == ["-DCSI_MULTI=ON", "-DLAB_DUAL_MODE=ON", core.FLAG]
    assert core.MARKER in (source / "main/control.h").read_text()
    assert core.MARKER not in (root / "main/control.h").read_text()
    assert "s31_mode_reply(answer)" in (source / "main/modes.c").read_text()
    assert "lab_mode_sent();" in (root / "main/modes.c").read_text()
    elf = b"esp_rom_software_reset_system\0"
    sources = core.evidence(source, root, dual.MODE, elf, install.digest(elf))
    assert not any("key" in name for name in sources)
    common = {
        "target": "s31",
        "mode_sources": {
            name: install.digest((dual.MODE / name).read_bytes())
            for name in ("lab_mode.h", "lab_mode.c")
        },
        "idf_commit": dual.iq_build.IDF,
        "partition_sha256": dual.TABLE_SHA256,
        "bootloader": {},
        "hardware_tested": False,
    }
    csi = dict(
        common,
        app="csi",
        s31_core_reset=True,
        core_sources=sources,
        configuration=dual.check_config(_config("s31"), "s31", "csi"),
        image=dual.check_image(csi_image(), "s31", "csi", s31_core_reset=True),
    )
    iq = dict(
        common,
        app="iq",
        configuration=dual.check_config(_config("s31"), "s31", "iq"),
        image=dual.check_image(ordinary_iq, "s31", "iq"),
    )
    return csi, iq


def test_only_core_csi_and_original_iq_are_accepted(tmp_path, reports):
    csi, iq = reports
    pair = dual.check_pair(csi, iq)
    assert pair["s31_core_reset"] and pair["csi"]["commands"][-1] == core.MARKER
    assert pair["iq"]["commands"] == dual.COMMANDS + dual.IQ_MARKERS["s31"]
    assert (
        dual.report_directory(False, False, s31_core_reset=True).name
        == "iq-dual-s31-core"
    )
    for variant in (
        {"s31_core_reset": False},
        {"core_sources": {}},
        {"s31_reset_bench": True},
        {"mode_group": "trial"},
        {"bench_sources": {}},
    ):
        with pytest.raises(ValueError):
            dual.check_pair(csi | variant, iq)
    for variant in (
        {"target": "c5"},
        {"stream_sources": {}},
        {"image": iq["image"] | {"sha256": "0" * 64}},
    ):
        with pytest.raises(ValueError):
            dual.check_pair(csi, iq | variant)
    with pytest.raises(ValueError):
        dual.check_image(csi_image(), "s31", "csi")
    with pytest.raises(ValueError):
        dual.check_image(_image("s31", "csi"), "s31", "csi", s31_core_reset=True)
    with pytest.raises(ValueError):
        dual.check_image(
            csi_image(), "s31", "csi", s31_core_reset=True, s31_reset_bench=True
        )
    for target, app, kwargs in (
        ("c5", "csi", {}),
        ("s31", "iq", {}),
        ("s31", "csi", {"sync_bench": True}),
        ("s31", "csi", {"s31_reset_bench": True}),
    ):
        with pytest.raises(ValueError):
            dual.stage(tmp_path / "invalid", target, app, s31_core_reset=True, **kwargs)
    (tmp_path / "run/src/main/control.h").write_text("different")
    with pytest.raises(ValueError):
        core.evidence(
            tmp_path / "run/src", dual.ROOT, dual.MODE, b"", install.digest(b"")
        )


def test_dry_run_selects_software_only_for_correct_pair(monkeypatch, capsys, reports):
    pair = dual.check_pair(*reports)
    monkeypatch.setattr(install, "load_pair", lambda a, b: (pair, []))
    monkeypatch.setattr(install, "SERIALS", {"SIM": 2})
    args = [
        "iq_install",
        "csi",
        "iq",
        "--serial",
        "SIM",
        "--port",
        "NO_PORT",
        "--mac",
        "001122334455",
    ]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(ValueError):
        install.main()
    for option in ("--iq-only", "--s31-reset-bench", "--clear-model"):
        monkeypatch.setattr(sys, "argv", args + [option])
        with pytest.raises(ValueError):
            install.main()
    monkeypatch.setattr(sys, "argv", args + ["--s31-core-reset"])
    install.main()
    assert '"iq_reset": "software"' in capsys.readouterr().out
    ordinary = dict(pair)
    del ordinary["s31_core_reset"]
    ordinary["csi"] = dual.check_image(_image("s31", "csi"), "s31", "csi")
    monkeypatch.setattr(install, "load_pair", lambda a, b: (ordinary, []))
    with pytest.raises(ValueError):
        install.main()
    monkeypatch.setattr(sys, "argv", args)
    install.main()
    assert '"iq_reset": "uart_rts"' in capsys.readouterr().out


def test_csi_inventory_and_mode_have_distinct_boot_ids(monkeypatch, reports):
    pair = dual.check_pair(*reports)
    mac = "001122334455"
    build = pair["csi"]["elf_sha256"]
    other = pair["iq"]["elf_sha256"]
    cap = parse_info(
        f"@CAP 1 2 {mac} 0.6.0 {build[:16]} 1111111111111111 42 1 0 0 4 1 3d1f7 usb,ethernet,air 1 |fixture".encode(),
        2,
    )
    reply = f"@MODE 1 {mac} 2222222222222222 csi {build} {other} valid 1 -\n".encode()
    board = {"firmware_id": 2, "port": "NO_PORT"}
    port = SimpleNamespace(write=len, readline=lambda n: reply, close=lambda: None)
    monkeypatch.setattr(install, "info", lambda board: cap)
    monkeypatch.setattr(install, "verify_usb", lambda board: None)
    monkeypatch.setattr(install, "open_port", lambda name, speed: port)
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    assert install.check_running(board, pair, mac, "0" * 16) == build[:16]
    cap["modes"] = []
    with pytest.raises(RuntimeError):
        install.check_running(board, pair, mac, "0" * 16)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "loader",
        "table",
        "ota",
        "csi",
        "iq",
        "wrong_model",
        "wrong_image",
        "implicit",
        "corrupt",
    ],
)
def test_only_csi_can_change(monkeypatch, ordinary_iq, fault):
    tool = Memory()
    original = _image("s31", "csi")
    build = original[176:184].hex()
    tool.data[0x10000 : 0x10000 + len(original)] = original
    tool.data[0x210000 : 0x210000 + len(ordinary_iq)] = ordinary_iq
    tool.data[0x8000:0x9000] = _table().ljust(4096, b"\xff")
    tool.data[0x410000:0x412000] = install.initial_ota()
    tool.data[0x412011] = 0x12
    monkeypatch.setattr(
        install, "S31_LOADERS", {install.digest(tool.data[0x2000 : 0x2000 + 14560])}
    )
    chunks = [
        (0x210000, ordinary_iq),
        (0x410000, install.initial_ota()),
        (0x10000, original if fault == "wrong_image" else csi_image()),
        (0x2000, b"unused"),
        (0x8000, _table()),
    ]
    off = {
        "loader": 0x2000,
        "table": 0x8000,
        "ota": 0x410001,
        "csi": 0x10000 + 176,
        "iq": 0x210002,
    }.get(fault)
    if off:
        tool.data[off] ^= 1
    tool.corrupt = fault == "corrupt"

    def run():
        install.program(
            tool,
            None,
            "c5" if fault == "wrong_model" else "s31",
            chunks,
            False,
            s31_reset_source=build if fault != "implicit" else None,
            s31_core_reset=fault != "implicit",
        )

    writes = [(0x10000, len(csi_image()))]
    if fault:
        with pytest.raises(RuntimeError if tool.corrupt else ValueError):
            run()
        assert tool.writes == (writes if tool.corrupt else [])
        return
    run()
    assert tool.writes == writes and tool.data[0x412011] == 0x12


def test_commit_requires_full_uart_write_and_drain(tmp_path):
    for h in (
        "sdkconfig",
        "driver/uart",
        "esp_rom_sys",
        "freertos/FreeRTOS",
        "freertos/task",
    ):
        p = tmp_path / (h + ".h")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    exe = _compile(
        tmp_path,
        r"""
#include <assert.h>
#include <stdbool.h>
#define CONFIG_IDF_TARGET_ESP32S31 1
#define LAB_S31_CORE_RESET 1
#define LAB_CSI_IMAGE 1
#define ESP_OK 0
#define UART_NUM_0 0
#define pdMS_TO_TICKS(ms) (ms)
static int writes,drains,resets,delays,short_write,timeout;
static int uart_write_bytes(int port,const char *data,int n){
    ++writes;return n-short_write;
}
static int uart_wait_tx_done(int port,int ms){++drains;assert(ms==1000);return timeout;}
static void vTaskDelay(int ms){assert(ms==100);++delays;}
static void esp_rom_software_reset_system(void){assert(delays==1);++resets;}
#include "s31_core_reset.h"
int main(void){
    const char *commit="@COMMIT 0123456789abcdef\n";
    assert(s31_mode_reply("@MODE 1 x\n"));
    assert(s31_mode_reply("@ERR COMMIT\n"));
    short_write=1; assert(!s31_mode_reply(commit)); assert(!drains);
    short_write=0; timeout=-1; assert(!s31_mode_reply(commit));
    assert(!resets && !delays && drains==1);
    timeout=0;assert(s31_mode_reply("@MODE 1 y\n"));assert(!resets);
    assert(s31_mode_reply(commit));assert(writes==6 && drains==2 && resets==1);
}
""",
    )
    subprocess.run([exe], check=True, timeout=3)
