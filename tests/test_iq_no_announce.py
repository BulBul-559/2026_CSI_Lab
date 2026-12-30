"""Compile the real control header with a fake clock, queues and ESP-NOW."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HEADER = Path(__file__).resolve().parents[1] / "main/control.h"
MARKER = b"CSI-LAB/SYNC/NO-ANNOUNCE/1\0"

HARNESS = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef int QueueHandle_t, esp_err_t;
typedef struct { uint8_t bytes[32]; } board_info_t;
typedef struct { uint8_t bytes[48]; } range_reply_t;
typedef struct { const uint8_t *src_addr, *des_addr; } esp_now_recv_info_t;
typedef struct { int channel, ifidx; bool encrypt; uint8_t peer_addr[6], lmk[16]; } esp_now_peer_info_t;
enum { ESP_OK, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE, WIFI_IF_STA, READ_RANGE=10 };
static const uint8_t lmk[16], external0[6]={7}, macs[3][6]={{0},{1},{2}};
static int id, source=-1, info_peer=-1, info_queue, ranges, stream_done;
static bool ready, frozen, used, use_native_usb;
static unsigned gen, until, board_replies;
static int64_t now;
static int64_t esp_timer_get_time(void){ return now; }
static bool receive_queue(int q,void *dst,int wait);
static void enqueue(int q,const void *data,int wait);
static void esp_now_send(const uint8_t *dest,const uint8_t *data,size_t len);
#define xQueueReceive receive_queue
#define xQueueSend enqueue
#define xQueueCreate(...) 1
#define ESP_ERROR_CHECK(...) ((void)0)
#define init_frame_cache() ((void)0)
#define init_board_info() ((void)0)
#define release_frame_cache() ((void)0)
#define reserve_frame_cache() ((void)0)
#define esp_timer_is_active(t) false
#define esp_timer_stop(t) ((void)0)
#define esp_wifi_set_csi(...) ((void)0)
#define esp_wifi_set_promiscuous(...) ((void)0)
#define esp_wifi_set_band_mode(...) ((void)0)
#define esp_wifi_set_protocol(...) ((void)0)
#define esp_wifi_set_bandwidth(...) ((void)0)
#define esp_wifi_set_channel(...) ((void)0)
#define reply_board(...) (++board_replies)
#define send_range(...) assert(false)
#define setup(...) ESP_OK
#define pdMS_TO_TICKS(ms) (ms)
#define vTaskDelay(ms) (now+=1000*(ms))
#include "control.h"

static bool queued;
static control_t message;
static unsigned sends, destinations, last_op, last_nonce;
static void enqueue(int q,const void *data,int wait){
    assert(q==controls && !queued && !wait);
    queued=true;
    memcpy(&message,data,sizeof message);
}
static bool receive_queue(int q,void *dst,int wait){
    assert(q==controls && !wait);
    if(!queued)return false;
    memcpy(dst,&message,sizeof message);
    queued=false;
    return true;
}
static void incoming(int peer,unsigned op,unsigned nonce){
    esp_now_recv_info_t info={address(peer),address(id)};
    control_t m={0x354c5443,op,nonce,0,0,0};
    on_control(&info,(const uint8_t*)&m,sizeof m);
}
static void esp_now_send(const uint8_t *dest,const uint8_t *data,size_t len){
    int peer=0;
    while(peer<3 && memcmp(dest,address(peer),6))peer++;
    assert(peer<3 && peer!=id && len==sizeof(control_t));
    control_t out;
    memcpy(&out,data,sizeof out);
    assert(out.magic==0x354c5443 && out.epoch);
    destinations|=1u<<peer;
    sends++;
    last_op=out.op;
    last_nonce=out.epoch;
    if(out.op==PRESENCE_QUERY)incoming(peer,PRESENCE_REPLY,out.epoch);
}
int main(void){
    init_control();
    for(id=0;id<3;id++){
        sends=destinations=board_replies=0;
        home();
        now+=349999+id*290000;
        service_control();
        assert(!sends);
        now++;
        service_control();
        assert(sends==EXPECTED_BEAT_SENDS);
        now+=1900000+id*37000;
        service_control();
        assert(sends==2*EXPECTED_BEAT_SENDS);
        if(sends)assert(last_op==ANNOUNCE && destinations==(7u^(1u<<id)));
        now+=100000000;
        ready=true;
        service_control();
        assert(sends==2*EXPECTED_BEAT_SENDS);
        ready=false;
        home();
        sends=destinations=0;
        int peer=(id+1)%3;
        incoming(peer,ANNOUNCE,1);
        char result[80];
        assert(presence(peer,0,result)==ESP_OK);
        assert(last_beat[peer]==now/1000 && !sends);
        assert(presence(peer,42,result)==ESP_OK);
        assert(sends==1 && last_op==PRESENCE_QUERY && last_nonce==42 && echoed[peer]==42);
        incoming(peer,PRESENCE_QUERY,43);
        service_control();
        assert(sends==2 && last_op==PRESENCE_REPLY && last_nonce==43 && destinations==(1u<<peer));
        incoming(peer,BOARD_QUERY,44);
        service_control();
        assert(board_replies==1 && sends==2);
        ready=true;
        incoming(peer,PRESENCE_QUERY,45);
        service_control();
        assert(presence(peer,46,result)==ESP_ERR_INVALID_STATE && sends==2);
    }
    return 0;
}
"""


@pytest.mark.parametrize(
    ("flags", "quiet"),
    [
        ([], False),
        (["-DLAB_CSI_IMAGE=1"], False),
        (["-DLAB_CSI_IMAGE=1", "-DLAB_IQ_SYNC_BENCH=1"], True),
    ],
    ids=["field", "dual-csi", "sync-bench"],
)
def test_idle_presence_only_disabled_for_sync_bench(tmp_path, flags, quiet):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("No host compiler")
    # Keep all includes in the isolated fixture. Never read the deployment keys.
    shutil.copyfile(HEADER, tmp_path / "control.h")
    for name in ("lab_keys.h", "frame_cache.h", "board_info.h", "cache_range.h"):
        (tmp_path / name).touch()
    source = tmp_path / "control_test.c"
    source.write_text(HARNESS, encoding="ascii")
    binary = tmp_path / "control_test.exe"
    if sys.platform.startswith("linux"):
        flags = [*flags, "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
    subprocess.run(
        [
            cc,
            "-std=c11",
            "-O2",
            "-s",
            "-Werror=implicit-function-declaration",
            *flags,
            f"-DEXPECTED_BEAT_SENDS={0 if quiet else 2}",
            source,
            "-o",
            binary,
        ],
        check=True,
        timeout=30,
    )
    assert binary.read_bytes().count(MARKER) == int(quiet)
    subprocess.run([binary], check=True, timeout=5)
