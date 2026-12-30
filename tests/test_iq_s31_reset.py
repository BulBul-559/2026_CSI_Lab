"""Offline S31-only reset probe. No actual port, local secrets or IDF access."""

import hashlib
import subprocess
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_iq_air_window_native import _compile
from test_iq_dual_build import _config, _image, _table
from test_iq_install import Memory

from csi_lab.board_info import parse_info
from tools.acceptance import iq_build_s31_reset as reset
from tools.acceptance import iq_dual_build as dual
from tools.acceptance import iq_field_restore as restore
from tools.acceptance import iq_install as install


def _app(app, extra=""):
    data = _image("s31", app)[:208] + b"\0".join(
        k.encode() for k in dual.COMMANDS + reset.markers(app) + (extra,)
    )
    return data + hashlib.sha256(data).digest()


def _report(app):
    return {
        "target": "s31",
        "app": app,
        "idf_commit": dual.iq_build.IDF,
        "partition_sha256": dual.TABLE_SHA256,
        "mode_sources": {
            name: dual.iq_build.digest((dual.MODE / name).read_bytes())
            for name in ("lab_mode.c", "lab_mode.h")
        },
        "configuration": dual.check_config(
            _config("s31") | reset.flags(app), "s31", app, s31_reset_bench=True
        ),
        "reset_sources": reset.fingerprints(dual.MODE, app),
        "s31_reset_bench": True,
        "image": dual.check_image(_app(app), "s31", app, s31_reset_bench=True),
        "bootloader": {},
    }


@pytest.mark.parametrize("app", ["csi", "iq"])
def test_exclusive_staging_and_elf(tmp_path, app):
    root = tmp_path / "run"
    source, flags = dual.stage(root, "s31", app, s31_reset_bench=True)
    assert flags == [reset.FLAG]
    assert {
        p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
    } == set(reset.fingerprints(dual.MODE, app)) | {"partitions.csv", "dual.defaults"}

    def verify(elf, *extra):
        elf += (
            b"esp_rom_software_reset_system\0"
            if app == "csi"
            else b"esp_psram_get_size\0"
        )
        return reset.evidence(
            source,
            dual.MODE,
            app,
            elf,
            dual.iq_build.digest(elf),
            ("main", "app_update", "esp_driver_uart", "esp_psram", *extra),
        )

    assert verify(b"stub") == reset.fingerprints(dual.MODE, app)
    with pytest.raises(ValueError):
        verify(b"esp_now_send\0")
    with pytest.raises(ValueError):
        verify(b"stub", "esp_wifi")
    with pytest.raises(ValueError):
        dual.stage(root, "s31", app, s31_reset_bench=True)
    (source / "main/extra.c").write_bytes(b"")
    with pytest.raises(ValueError):
        verify(b"stub")
    with pytest.raises(ValueError):
        dual.stage(tmp_path / "c5", "c5", app, s31_reset_bench=True)
    for key in (
        "sync_bench",
        "s31_rx_bench",
        "stream_bench",
        "mode_bench",
        "blocks_bench",
        "iram_drain",
    ):
        with pytest.raises(ValueError):
            dual.stage(tmp_path / key, "s31", app, s31_reset_bench=True, **{key: True})


@pytest.mark.parametrize("app", ["csi", "iq"])
def test_enforce_trial_image_and_psram(app):
    report = _report(app)
    for k, v in reset.flags(app).items():
        with pytest.raises(ValueError):
            dual.check_config(
                report["configuration"] | {k: not v}, "s31", app, s31_reset_bench=True
            )
    for bad in (_app(app, "S31SNAP "), _app(app, "@IPREP "), _image("s31", app)):
        with pytest.raises(ValueError):
            dual.check_image(bad, "s31", app, s31_reset_bench=True)
    with pytest.raises(ValueError):
        dual.check_image(_app(app), "s31", app)
    with pytest.raises(ValueError):
        dual.check_image(_app(app), "s31", app, s31_reset_bench=True, mode_bench=True)


def test_exclusive_pair_and_opt_in():
    csi, iq = _report("csi"), _report("iq")
    pair = dual.check_pair(csi, iq)
    assert pair["s31_reset_bench"] is True and not pair["hardware_tested"]
    assert (
        dual.report_directory(False, False, s31_reset_bench=True).name
        == "iq-dual-reset"
    )
    for k, v in (
        ("target", "c5"),
        ("s31_reset_bench", False),
        ("reset_sources", {}),
        ("stream_sources", {}),
        ("mode_group", "x"),
    ):
        with pytest.raises(ValueError):
            dual.check_pair(csi, iq | {k: v})

    def scope(pair, fid=2, **kw):
        opts = {"s31_reset_bench": True, "iq_only": False, "clear_model": False}
        install.check_reset_scope({"firmware_id": fid}, pair, **(opts | kw))

    scope(pair)
    for opts in (
        {"fid": 0},
        {"clear_model": True},
        {"iq_only": True},
        {"s31_reset_bench": False},
    ):
        with pytest.raises(ValueError):
            scope(pair, **opts)
    with pytest.raises(ValueError):
        scope({"target": "s31"})
    changed = deepcopy(pair)
    changed["iq"]["commands"] = ()
    with pytest.raises(ValueError):
        scope(changed)


@pytest.mark.parametrize(
    "bad", [None, "loader", "table", "ota", "app", "iq", "corruption"]
)
def test_only_slot_bytes_are_updated(monkeypatch, bad):
    tool = Memory()
    table = _table()
    original = _image("s31", "csi")
    build = original[176:184].hex()
    tool.data[0x10000 : 0x10000 + len(original)] = original
    tool.data[0x8000:0x9000] = table.ljust(4096, b"\xff")
    tool.data[0x410000:0x412000] = install.initial_ota()
    tool.data[0x412111] = 5
    monkeypatch.setattr(
        install, "S31_LOADERS", {install.digest(tool.data[0x2000 : 0x2000 + 14560])}
    )
    chunks = [
        (0x210000, _image("s31", "iq") if bad == "iq" else _app("iq")),
        (0x410000, install.initial_ota()),
        (0x10000, _app("csi")),
        (0x2000, b"unused"),
        (0x8000, table),
    ]
    at = {"loader": 0x2000, "table": 0x8FF0, "ota": 0x410004, "app": 0x10000 + 176}.get(
        bad
    )
    if at:
        tool.data[at] ^= 1
    tool.corrupt = bad == "corruption"
    if not bad:
        with pytest.raises(ValueError):
            install.program(tool, None, "s31", chunks, False)
        assert not tool.writes

    def run():
        install.program(tool, None, "s31", chunks, False, s31_reset_source=build)

    if bad:
        with pytest.raises(RuntimeError if tool.corrupt else ValueError):
            run()
        assert tool.writes == ([(0x210000, len(_app("iq")))] if tool.corrupt else [])
        return
    run()
    assert tool.writes == [(0x210000, len(_app("iq"))), (0x10000, len(_app("csi")))]
    assert tool.data[0x412111] == 5


_STUB = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lab_mode.h"
#define LAB_S31_RESET_BENCH 1
#define CONFIG_IDF_TARGET_ESP32S31 1
#define ESP_OK 0
#define ESP_FAIL -1
#define ESP_ERROR_CHECK(x) do { if ((x)!=0) exit(4); } while (0)
#define UART_NUM_0 0
#define portMAX_DELAY 1000
#define pdMS_TO_TICKS(ms) (ms)
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_8BIT 2
#define uart_driver_install(...) 0
#define uart_set_baudrate(port,rate) ((rate)==EXPECTED?0:1)
#define heap_caps_get_largest_free_block(flags) (bad_ram ? 512 : RAM)
#define esp_psram_get_size() RAM
#define esp_psram_is_initialized() 1
#define esp_rom_get_reset_reason(n) 3
#define esp_reset_reason() 3
#define esp_timer_get_time() 42
#define vTaskDelay(ms) do { if (ms!=100) exit(3); } while (0)
#define esp_rom_software_reset_system() puts("SYSTEM")
#define CONFIG_SPIRAM_BOOT_INIT 1
#define CONFIG_SPIRAM_BOOT_HW_INIT 1
#define CONFIG_SPIRAM_MEMTEST 1
#define CONFIG_SPIRAM_MODE_OCT 1
#define CONFIG_SPIRAM_SPEED 250
#define CONFIG_SPIRAM_USE_CAPS_ALLOC 1
#ifdef LAB_CSI_IMAGE
#define RAM 0
#define EXPECTED 921600
#define TEST_APP "csi"
#else
#define RAM (32*1024*1024)
#define EXPECTED 2000000
#define TEST_APP "iq"
#endif
static bool bad_ram;
static bool unsent;
static int uart_read_bytes(int port,uint8_t *data,int n,int delay){
    int c=getchar();
    if (c==EOF) exit(0);
    *data=(uint8_t)c;
    return 1;
}
static int uart_write_bytes(int port,const char *data,int n){ return (int)fwrite(data,1,n,stdout); }
static int uart_wait_tx_done(int port,int delay){ return unsent ? -1:0; }
void lab_mode_init(void){}
bool lab_mode_reserved(void){return false;}
void lab_mode_sent(void){puts("CPU");}
bool lab_mode_command(const char *line,bool idle,char *out,size_t cap){
    if(!strcmp(line,"MINFO"))
        snprintf(out,cap,"@MODE 1 001122334455 aabbccdd11223344 " TEST_APP " %064d %064d valid 1 -\n",11,22);
    else if(!strcmp(line,"MCOMMIT ok"))
        snprintf(out,cap,"@COMMIT 0000000000000001\n");
    else return false;
    return true;
}
#include "s31_reset_uart.c"
int main(int argc,char **argv){
    bad_ram=argc>1 && !strcmp(argv[1],"ram");
    unsent=argc>1 && !strcmp(argv[1],"unsent");
    app_main();
    return 0;
}
"""


@pytest.mark.parametrize("app", ["csi", "iq"])
def test_uart_and_field_restore_with_fake_idf(tmp_path, app, monkeypatch):
    for h in (
        "sdkconfig",
        "driver/uart",
        "esp_rom_sys",
        "esp_system",
        "esp_timer",
        "esp_heap_caps",
        "freertos/FreeRTOS",
        "freertos/task",
        "esp_psram",
    ):
        p = tmp_path / (h + ".h")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    exe = _compile(
        tmp_path, ("#define LAB_CSI_IMAGE 1\n" if app == "csi" else "") + _STUB
    )

    def run(flag=""):
        return subprocess.run(
            [exe, flag],
            check=False,
            input=b"\nINFO\nMINFO\nSRESET\nSTART\nMCOMMIT ok\n",
            capture_output=True,
            timeout=3,
        )

    response = run()
    lines = response.stdout.splitlines()
    assert response.returncode == 0
    assert lines[-4].startswith(f"@SRESET 1 {app} aabbccdd11223344 3 ".encode())
    assert lines[-4].endswith((" 1 " + reset.MARKER + app).encode())
    assert lines[-3:-1] == [b"@ERR RESET_ONLY", b"@COMMIT 0000000000000001"]
    assert lines[-1] == (b"SYSTEM" if app == "csi" else b"CPU")
    assert run("unsent").stdout.splitlines()[-1].startswith(b"@COMMIT ")
    if app == "iq":
        assert run("ram").returncode == 4 and lines[0] == b"@ERR RESET_ONLY"
        return
    assert lines[1] == b"@LAB 2 0 0 0 0 0 0 0 0"
    before = parse_info(lines[0], 2)
    port = SimpleNamespace(
        write=len, readline=lambda n: lines[2] + b"\n", close=lambda: None
    )
    monkeypatch.setattr(install, "verify_usb", lambda board: None)
    monkeypatch.setattr(install, "info", lambda board: before)
    monkeypatch.setattr(install, "open_port", lambda name, baud: port)
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    board = {"firmware_id": 2, "port": "fake"}
    mac = "001122334455"
    _, mode = restore.check_idle(board, "s31", mac)
    pair = {
        "s31_reset_bench": True,
        "target": "s31",
        "csi": {"elf_sha256": mode.running_elf},
        "iq": {"elf_sha256": mode.other_elf},
    }
    assert install.check_running(board, pair, mac, "0" * 16) == mode.running_elf[:16]
    with pytest.raises(RuntimeError):
        before["bands"] = ["2.4"]
        install.check_running(board, pair, mac, "0" * 16)
