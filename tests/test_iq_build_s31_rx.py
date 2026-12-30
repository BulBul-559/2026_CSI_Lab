"""No serial or radio access. Host C stubs exercise the S31 one-shot callback."""

import hashlib
import shutil
import subprocess

import pytest
from test_iq_dual_build import _config, _image

from tools.acceptance import iq_build_s31_rx as rx
from tools.acceptance import iq_dual_build as dual


def test_s31_bench_is_explicit_and_does_not_upgrade_tx_only(tmp_path):
    for flag in (
        "sync_bench",
        "stream_bench",
        "blocks_bench",
        "mode_bench",
        "iram_drain",
    ):
        with pytest.raises(ValueError):
            dual.stage(tmp_path, "s31", "iq", s31_rx_bench=True, **{flag: True})
    with pytest.raises(ValueError):
        dual.stage(tmp_path, "c5", "iq", s31_rx_bench=True)
    config = _config("s31")
    with pytest.raises(ValueError, match="FREERTOS"):
        dual.check_config(config, "s31", "iq", s31_rx_bench=True)
    config.update(FREERTOS_HZ=1000, FREERTOS_UNICORE=False)
    dual.check_config(config, "s31", "iq", s31_rx_bench=True)
    image = _image("s31", "iq", bench=True)
    with pytest.raises(ValueError, match="missing"):
        dual.check_image(image, "s31", "iq", s31_rx_bench=True)
    packet = image[:-32] + rx.MARKER.encode()
    image = packet + hashlib.sha256(packet).digest()
    for flags in ({}, {"sync_bench": True}, {"stream_bench": True}):
        with pytest.raises(ValueError):
            dual.check_image(image, "s31", "iq", **flags)
    common = {
        "target": "s31",
        "mode_sources": {},
        "partition_sha256": dual.TABLE_SHA256,
        "idf_commit": dual.iq_build.IDF,
        "bootloader": {},
    }
    csi = dict(
        common,
        app="csi",
        bench_sources={"iq_tx_wire.h": "wire"},
        image=dual.check_image(
            _image("s31", "csi", bench=True), "s31", "csi", sync_bench=True
        ),
    )
    old = dict(
        common, app="iq", image=dual.check_image(_image("s31", "iq"), "s31", "iq")
    )
    assert "s31_rx_bench" not in dual.check_pair(csi, old)
    iq = dict(
        common,
        app="iq",
        bench_sources=dict.fromkeys(rx.FILES, "wire"),
        s31_rx_bench=True,
        image=dual.check_image(image, "s31", "iq", s31_rx_bench=True),
    )
    pair = dual.check_pair(csi, iq)
    assert (
        pair["s31_rx_bench"] and pair["sync_bench"] and pair["anchor_pairs"] == 179456
    )
    assert (
        dual.report_directory(True, False, s31_rx_bench=True).name
        == "iq-dual-bench-s31-rx"
    )
    for altered in (
        {"bench_sources": {}},
        {"s31_rx_bench": False},
        {"anchor_pairs": 163840},
    ):
        with pytest.raises(ValueError):
            dual.check_pair(csi, {**iq, **altered})
    with pytest.raises(ValueError):
        dual.check_pair({**csi, "bench_sources": {"iq_tx_wire.h": "stale"}}, iq)


def test_s31_overlay_does_not_start_phy_or_stream_on_boot(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires sealed IQ sources")
    original, _ = dual.stage(tmp_path / "original", "s31", "iq")
    source, flags = dual.stage(tmp_path / "bench", "s31", "iq", s31_rx_bench=True)
    assert "-DLAB_S31_RX_BENCH=ON" in flags
    main = source / "main"
    radio = (main / "radio.inc").read_text(encoding="utf-8")
    assert (
        "esp_wifi_set_channel(11," in radio and "esp_wifi_set_promiscuous" not in radio
    )
    assert "esp_phy_rftest_config" not in radio
    snapshot = (main / "snapshot.c").read_text(encoding="utf-8")
    assert "radio_configure(" not in snapshot and "diagnostic_start();" not in snapshot
    assert "REC 179456 1" in snapshot and "REC 8257536 1" in snapshot
    assert "STSTART" not in snapshot
    points = [
        snapshot.index(token)
        for token in (
            "anchor_gate()",
            "parlio_rx_soft_delimiter_start_stop(unit, delimiter, true)",
            "while (remaining)",
            "DMA_OVERRUN",
            "DMA_SEQUENCE",
            "FIFO_OVERFLOW",
            "lab_mode_command(line,",
            "anchor_prepare(line,",
            "bench_wipe(bench.tag",
            "const char *failure = capture(",
            "anchor_result()",
            "esp_rom_crc32_le(",
            '"DATA %u ',
            "send_bytes(buffer, 2u * pairs)",
        )
    ]
    assert points == sorted(points)
    previous = (original / "main/snapshot.c").read_text(encoding="utf-8")
    assert "anchor" not in previous and "diagnostic_start();" in previous
    assert (
        snapshot.split("while (remaining)", 1)[1].split("static void send_bytes", 1)[0]
        == previous.split("while (remaining)", 1)[1].split("static void send_bytes", 1)[
            0
        ]
    )
    assert not any(
        "esp_now_send(" in (main / n).read_text(encoding="utf-8") for n in rx.FILES
    )
    with pytest.raises(ValueError):
        rx.apply(source, dual.MODE)


def test_s31_does_not_capture_on_timeout_cancel_replay_or_invalid_frame(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Host C compiler unavailable")
    (tmp_path / "esp_now.h").write_text("")
    (tmp_path / "s31_rx_parse.inc").write_text(
        rx.parser((dual.MODE / "iq_rx_bench.h").read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    source = tmp_path / "rx.c"
    source.write_text(
        r"""
#define _POSIX_C_SOURCE 200809L
#define LAB_S31_RX_BENCH 1
#define CONFIG_IDF_TARGET_ESP32S31 1
#define CONFIG_FREERTOS_UNICORE 0
#include <stdio.h>
#include <inttypes.h>
#include <assert.h>
#include "iq_tx_wire.h"
typedef int portMUX_TYPE, wifi_second_chan_t, esp_err_t, receiver_config_t;
typedef struct { unsigned channel; uint32_t timestamp; } meta_t;
typedef struct { uint8_t *src_addr, *des_addr; meta_t *rx_ctrl; } esp_now_recv_info_t;
enum {portMUX_INITIALIZER_UNLOCKED=0, ESP_OK=0, WIFI_SECOND_CHAN_NONE=0, UART_NUM_0=0,
      WIFI_MODE_NULL=0, MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2};
static bool reserved,cancel,emit,late;
static int64_t now;
static int handoffs, registered, steps;
static char answer[256];
static uint8_t storage;
static int64_t esp_timer_get_time(void) {return ++now;}
static bool lab_mode_reserved(void) {return reserved;}
static bool lab_mode_command(const char *cmd,bool idle,char *p,size_t n) {
    assert(!strcmp(cmd,"MINFO") && idle);
    snprintf(p,n,"@MODE 1 020000000001 0123456789abcdef iq x y valid 1 -\n");
    return true;
}
static void send_bytes(const void *line, unsigned n){
    assert(n<sizeof(answer)); memcpy(answer,line,n);answer[n]=0;
}
static void vTaskDelay(int ticks);
static void taskENTER_CRITICAL(int *mux){assert(!(*mux)++);}
static void taskEXIT_CRITICAL(int *mux){assert(--(*mux)==0);}
static int esp_wifi_get_channel(uint8_t *channel,int *sec){*channel=11;*sec=0;return 0;}
static int uart_get_buffered_data_len(int id,size_t *n){*n=cancel;return 0;}
static void *heap_caps_malloc(unsigned n,int caps){assert(n==358912);return &storage;}
static void radio_configure(const int *c){assert(!registered);++handoffs;}
#define diagnostic_start()
#define uart_wait_tx_done(...) 0
#define esp_wifi_set_mode(...) 0
#define esp_wifi_set_channel(...) 0
#define esp_wifi_set_promiscuous(...) 0
#define esp_now_init() 0
#define esp_now_register_recv_cb(...) (registered=1,0)
#define esp_now_unregister_recv_cb() (registered=0,0)
#define esp_now_deinit() 0
#define esp_phy_rftest_config(...)
#include "iq_rx_s31.h"
static void fire(void) {
    uint8_t src[6]={2,0,0,0,0,2},dst[6]={255,255,255,255,255,255};
    meta_t rx={11,UINT32_MAX};
    esp_now_recv_info_t info={src,dst,&rx};
    iq_tx_frame_t f={.magic={'I','Q','B','1'},.kind='R',.channel=11,.round_id=1};
    memcpy(f.source,src,6);memset(f.token,1,32);
    #define RECV() anchor_receive(&info,(uint8_t*)&f,sizeof(f))
    int64_t prev=bench.callback_us;
    src[0]=4; RECV(); src[0]=2;
    rx.channel=6; RECV(); rx.channel=11;
    dst[0]=0; RECV(); dst[0]=255;
    f.token[24]=2; RECV(); f.token[24]=1;
    f.kind='D'; RECV(); f.kind='R';
    f.round_id=2; RECV(); f.round_id=1;
    assert(bench.callback_us==prev);
    RECV(); prev=bench.callback_us; RECV();assert(bench.callback_us==prev);
}
static void vTaskDelay(int ticks) {
    now+=1000*ticks;
    assert(++steps<3000);
    if(registered && emit) {emit=false;if(late)now=bench.expires-10;fire();}
}
static const char *arm(void) {
    char cmd[]="IARM 0123456789abcdef 020000000002 1 "
               "0101010101010101010101010101010101010101010101010101010101010101 49500 1000";
    uint8_t *out=NULL;
    int config=1;
    const char *error=anchor_prepare(cmd,&config,&out);
    bench_wipe(bench.tag,sizeof(bench.tag));
    assert(!cmd[0] && !registered && !bench.armed);
    return error;
}
int main(void) {
    reserved=true;assert(!strcmp(arm(),"ERR IARM ARG\n"));reserved=false;
    assert(!bench.consumed);
    assert(!strcmp(arm(),"ERR IARM TIMEOUT\n"));
    fire();assert(!bench.callback_us && !handoffs);
    assert(!strcmp(arm(),"ERR IARM CSI_REQUIRED\n"));
    memset(&bench,0,sizeof(bench));
    cancel=true;assert(!strcmp(arm(),"ERR IARM CANCELLED\n"));cancel=false;
    assert(!handoffs && bench.consumed);
    memset(&bench,0,sizeof(bench));
    emit=late=true;assert(!strcmp(arm(),"ERR IARM TIMEOUT\n"));late=false;
    assert(!handoffs && !bench.listening);
    memset(&bench,0,sizeof(bench));bench.direct=true;
    assert(!strcmp(arm(),"ERR IARM CSI_REQUIRED\n"));
    memset(&bench,0,sizeof(bench));emit=true;
    assert(arm()==NULL && handoffs==1 && bench.listening);
    assert(!strcmp(answer,"IARMED 0123456789abcdef 1\n"));
    assert(bench.callback_us>0 && anchor_gate());
    assert(bench.proxy_us-bench.callback_us>=49500 && bench.proxy_us-bench.callback_us<=49600);
    anchor_result();assert(!strncmp(answer,"@ANCHOR 1 4294967295 ",21));
    now+=101;assert(!anchor_gate());
    assert(!strcmp(arm(),"ERR IARM CSI_REQUIRED\n") && handoffs==1);
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "rx.exe"
    subprocess.run(
        [cc, "-std=c11", "-I", tmp_path, "-I", dual.MODE, source, "-o", binary],
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)
