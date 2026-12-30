"""Run the maintenance transport offline with signed synthetic wire data."""

import hmac
import shutil
import subprocess

import pytest

from tools.acceptance import iq_build_mode
from tools.acceptance.iq_dual_build import MODE


def test_bridge_overlay_removes_regular_dispatch_and_keeps_serial_rescue(tmp_path):
    source = (MODE.parents[1] / "main/modes.c").read_text(encoding="utf-8")
    app = iq_build_mode._csi(source).split("void app_main(void)", 1)[1]
    assert "mode_bench_init();" in app
    assert 'if (!strncmp(line,"WBR ",4))' in app
    assert 'strcmp(line,"MINFO") && mode_bench_bridge_busy()' in app
    assert "else if(lab_mode_command(line,true,answer,sizeof(answer)))" in app
    for forbidden in (
        "ethernet_init();",
        "ethernet_poll();",
        "service_control();",
        "iq_tx_poll();",
        "else command(line);",
    ):
        assert forbidden not in app
    paths = [tmp_path / "bridge", tmp_path / "leaf"]
    for path in paths:
        path.mkdir()
        iq_build_mode._authority(tmp_path, path)
    assert (paths[0] / "mode_group.id").read_text() == (
        paths[1] / "mode_group.id"
    ).read_text()
    assert len((paths[0] / "mode_group.id").read_text()) == 32
    assert (paths[0] / "mode_auth.h").read_bytes() == (
        paths[1] / "mode_auth.h"
    ).read_bytes()
    (tmp_path / "iq-dual-mode-private/authority.bin").write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="Incomplete"):
        iq_build_mode._authority(tmp_path, paths[0])


def _fixtures():
    """Stand in for PSA with a fixed transcript, including both MACs."""
    records = []
    leaf = "020000000001"
    boot = "1" * 16
    op = "2" * 16
    info = f"@MODE 1 {leaf} {boot} csi {'3' * 64} {'4' * 64} pending 1 {op}\n"
    prep = f"MPREP {op} {boot} csi {'3' * 64} 30000 2147483647 {leaf}"
    assert len(info) == 199 and len(prep) <= 143

    def signed(src, dst, kind, nonce, text):
        macs = bytes.fromhex(f"0200000000{src:02x}0200000000{dst:02x}")
        msg = macs + b"LM1" + kind.encode() + bytes([nonce]) * 12
        msg += text.encode().ljust(200, b"\0")
        tag = hmac.digest(b"synthetic test key", msg, "sha256")
        records.append("{" + ",".join(map(str, msg + tag)) + "}")

    for peer in (0, 2):
        signed(peer, 1, "Q", 0x11, "")
        signed(1, peer, "R", 0x22, "11" * 12)
        signed(peer, 1, "C", 0x22, "MINFO")
        signed(1, peer, "A", 0x22, info)
        signed(peer, 1, "C", 0x22, prep)
        signed(1, peer, "A", 0x22, f"@PREP {op}\n")
        signed(1, peer, "A", 0x22, "@ERR BUSY\n")
        signed(peer, 1, "C", 0x22, "STOP")
    return (
        f'#define INFO "{info.rstrip()}\\n"\n#define PREP "{prep}"\n'
        "static const unsigned char cases[][260]={" + ",\n".join(records) + "};\n"
    )


def test_ch11_bridge_and_leaf_signed_transcript(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("No host compiler")
    for header in (
        "esp_now.h",
        "esp_random.h",
        "esp_timer.h",
        "esp_wifi.h",
        "lab_keys.h",
        "mode_peers.h",
        "mode_auth.h",
        "freertos/FreeRTOS.h",
        "freertos/queue.h",
        "psa/crypto.h",
    ):
        path = tmp_path / header
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    shutil.copyfile(MODE / "mode_bench.c", tmp_path / "mode_bench.c")
    (tmp_path / "cases.h").write_text(_fixtures())
    source = tmp_path / "test.c"
    source.write_text(
        r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <stdbool.h>
#include "cases.h"
#define LAB_CSI_IMAGE 1
#define LAB_IQ_MODE_BENCH 1
#define ESP_OK 0
#define WIFI_SECOND_CHAN_NONE 0
#define WIFI_IF_STA 0
#define PSA_SUCCESS 0
#define PSA_ALG_HMAC(a) 1
#define PSA_KEY_ATTRIBUTES_INIT 0
#define psa_crypto_init() 0
#define psa_set_key_type(a,b)
#define psa_set_key_usage_flags(a,b)
#define psa_set_key_algorithm(a,b)
#define psa_reset_key_attributes(a)
#define psa_import_key(a,b,c,d) 0
#define esp_now_register_recv_cb(cb) 0
#define esp_now_unregister_recv_cb() 0
#define xQueueCreate(n,s) 1
typedef int psa_key_attributes_t, psa_status_t, psa_algorithm_t, mbedtls_svc_key_id_t;
typedef int QueueHandle_t, wifi_second_chan_t;
typedef struct {int channel;} meta_t;
typedef struct {const uint8_t *src_addr, *des_addr;meta_t *rx_ctrl;} esp_now_recv_info_t;
static const uint8_t external0[6]={2},macs[][6]={{2},{2,0,0,0,0,1},{2,0,0,0,0,2}};
static int id, sent, calls, actions, lost, channel=11, queued;
static bool reserved;
static int64_t now;
static int64_t esp_timer_get_time(void) {return now;}
static void esp_fill_random(uint8_t *p,size_t n){memset(p,id==1?0x22:0x11,n);}
static int esp_wifi_get_mac(int n,uint8_t *p){memcpy(p,macs[id],6);return 0;}
static int esp_wifi_get_channel(uint8_t *p,int *s){
    assert(*s==255);*p=channel;*(uint8_t*)s=0;return 0;
}
static int esp_now_send(const uint8_t *,const uint8_t *,size_t);
static int xQueueSend(int,void *,int),xQueueReceive(int,void *,int);
static void xQueueReset(int q){queued=0;}
static int psa_mac_compute(int key,int alg,const uint8_t *msg,size_t n,uint8_t *tag,size_t cap,size_t *out){
    assert(n==228 && cap==32);
    for(size_t i=0;i<sizeof(cases)/sizeof(cases[0]);i++)
        if(!memcmp(cases[i],msg,n)){memcpy(tag,cases[i]+n,32);*out=32;return 0;}
    return -1;
}
static int psa_mac_verify(int key,int alg,const uint8_t *msg,size_t n,const uint8_t *tag,size_t cap){
    uint8_t check[32];size_t out;
    return psa_mac_compute(key,alg,msg,n,check,cap,&out)||memcmp(tag,check,32);
}
#include "mode_bench.c"
bool lab_mode_reserved(void){return reserved;}
void lab_mode_sent(void){actions++;}
bool lab_mode_command(const char *cmd,bool idle,char *out,size_t n){
    assert(idle);calls++;
    if(!strcmp(cmd,"MINFO"))snprintf(out,n,"%s",INFO);
    else{assert(!strcmp(cmd,PREP));snprintf(out,n,"@PREP 2222222222222222\n");}
    return true;
}
static incoming_t event;
static packet_t answer;
static int xQueueSend(int q,void *m,int ms){
    assert(!queued);memcpy(&event,m,sizeof(event));queued=1;return 1;
}
static int xQueueReceive(int q,void *m,int ms){
    if(!queued){now+=10000;return 0;}
    memcpy(m,&event,sizeof(event));queued=0;return 1;
}
static void receive(int src,int dst,int row,int ch,int corrupt){
    packet_t wire;memcpy(&wire,cases[row]+12,sizeof(wire));
    if(corrupt)wire.tag[31]^=1;
    meta_t meta={ch};
    esp_now_recv_info_t info={macs[src],macs[dst],&meta};
    receive_mode(&info,(uint8_t*)&wire,sizeof(wire));
}
static int esp_now_send(const uint8_t *peer,const uint8_t *data,size_t n){
    assert(n==248);memcpy(&answer,data,n);sent++;
    if(id==1)return 0;
    assert(!memcmp(peer,macs[1],6));
    if (answer.kind=='Q' && lost!=1)receive(1,id,id==2?9:1,11,0);
    if (answer.kind=='C' && lost!=2)receive(1,id,(id==2?8:0)+(!strcmp(answer.text,PREP)?5:3),11,0);
    return 0;
}
static void start(int station){
    id=station;memset(&radio,0,sizeof(radio));mode_bench_init();assert(radio.ready);
    calls=sent=actions=queued=0;now=1000;lost=0;
}
int main(void){
    start(1);
    receive(0,1,0,1,0);receive(0,2,0,11,0);receive(1,1,0,11,0);assert(!queued);
    receive(0,1,0,11,1);mode_bench_poll();assert(!sent && !calls);
    receive(2,1,0,11,0);mode_bench_poll();assert(!sent && !calls);
    receive(0,1,4,11,0);mode_bench_poll();assert(!sent && !calls);
    receive(0,1,0,11,0);mode_bench_poll();assert(sent==1 && answer.kind=='R');
    receive(0,1,7,11,0);mode_bench_poll();assert(!calls);
    receive(0,1,4,11,1);mode_bench_poll();assert(!calls);
    now+=500000;receive(0,1,4,11,0);mode_bench_poll();assert(!calls);
    receive(0,1,0,11,0);mode_bench_poll();
    receive(0,1,4,11,0);mode_bench_poll();assert(calls==1 && actions==1);
    receive(0,1,4,11,0);mode_bench_poll();assert(calls==1 && actions==1);
    receive(2,1,8,11,0);mode_bench_poll();
    receive(2,1,12,11,0);mode_bench_poll();assert(calls==1 && !strcmp(answer.text,"@ERR BUSY\n"));
    char out[256];
#define PREFIX "WBR 1111111111111111 020000000001 "
#define WBR(x) mode_bench_bridge(x,out,sizeof(out))
    WBR(PREFIX "MINFO");assert(!strcmp(out,"@WERR UNAVAILABLE\n"));
    for(int i=0;i<=2;i+=2){
        start(i);
        reserved=true;WBR(PREFIX "MINFO");assert(!sent);reserved=false;
        channel=1;WBR(PREFIX "MINFO");assert(!sent);channel=11;
        WBR(PREFIX "STOP");assert(!sent);
        WBR("WBR 1111111111111112 020000000001 MINFO");assert(!sent);
        WBR("WBR 1111111111111111 020000000002 MINFO");assert(!sent);
        WBR(PREFIX "MINFO");assert(!strcmp(out,"@WBR 020000000001 " INFO) && sent==2);
        lost=1;WBR(PREFIX "MINFO");assert(!strcmp(out,"@WERR CHALLENGE\n") && sent==3);
        lost=2;WBR(PREFIX "MINFO");assert(!strcmp(out,"@WERR UNKNOWN\n") && sent==5);
        assert(!mode_bench_bridge_busy());
        WBR(PREFIX PREP);assert(!strcmp(out,"@WERR UNKNOWN\n") && mode_bench_bridge_busy());
        now+=31000000;assert(!mode_bench_bridge_busy());
        lost=0;WBR(PREFIX PREP);assert(!strcmp(out,"@WBR 020000000001 @PREP 2222222222222222\n"));
        assert(mode_bench_bridge_busy());
        WBR(PREFIX "MINFO");assert(!strcmp(out,"@WBR 020000000001 " INFO));
        bridge_reservation("MABORT 3333333333333333 x","@ABORT 3333333333333333\n");
        assert(mode_bench_bridge_busy());
        bridge_reservation("MABORT 2222222222222222 x","@ABORT 2222222222222222\n");
        assert(!mode_bench_bridge_busy());
    }
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "mock.exe"
    subprocess.run(
        [cc, "-std=c11", "-I", tmp_path, "-I", MODE, source, "-o", binary], check=True
    )
    subprocess.run([binary], check=True, timeout=10)


def test_tx_ready_reproduces_idf_low_byte_channel_write(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("No host compiler")
    source = (MODE.parents[1] / "main/modes.c").read_text(encoding="utf-8")
    begin = source.index("typedef struct {", source.index('#include "readout.h"'))
    end = source.index("static bool tx_bench_home(", begin)
    (tmp_path / "tx_ready.h").write_text(source[begin:end], encoding="utf-8")
    probe = tmp_path / "ready.c"
    probe.write_text(
        r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int wifi_second_chan_t,esp_err_t,wifi_bandwidth_t;
typedef struct {int phymode,rate;} esp_now_rate_config_t;
enum {ESP_OK=0,WIFI_IF_STA=0,WIFI_SECOND_CHAN_NONE=0,WIFI_PHY_MODE_HE20=6,WIFI_PHY_RATE_MCS0_LGI=16};
static int temperature=37000,channel=11,secondary=0,recognize=1,rate_rc=0,rate_calls=0;
static int controls=1,queue=2,timer=0,counts[3]={0};
static bool busy=false,reserved=false,held=false;
static uint8_t bc[6];
static int esp_wifi_get_channel(uint8_t *p,int *s){
    assert(*s==255 && *p==0);
    *p=channel;
    if(recognize)*(uint8_t *)s=secondary;
    return 0;
}
static bool idle_radio(void){return true;}
static bool lab_mode_reserved(void){return reserved;}
static bool esp_timer_is_active(int t){return t;}
static int die_milli_c(void){return temperature;}
static int uxQueueMessagesWaiting(int q){return counts[q];}
static int esp_now_set_peer_rate_config(uint8_t *p,esp_now_rate_config_t *cfg){
    assert(p==bc && cfg->phymode==6 && cfg->rate==16);rate_calls++;return rate_rc;
}
static int esp_wifi_get_protocol(int iface,uint8_t *p){*p=39;return 0;}
static int esp_wifi_get_bandwidth(int iface,int *p){*p=1;return 0;}
typedef struct { uint8_t bytes[50]; } iq_tx_frame_t;
typedef struct { int64_t enter_us,return_us; } iq_tx_submission_t;
static int64_t now=4294967288LL;
static int sends,send_error;
static int64_t esp_timer_get_time(void){return now;}
static int esp_now_send(const uint8_t *dest,const uint8_t *data,size_t len){
    assert(dest==bc && data && len==50);
    sends++;now+=27;return send_error;
}
static bool iq_tx_reserved(void){return held;}
static bool iq_tx_command(const char*,char*,size_t);
#include "tx_ready.h"
static bool iq_tx_command(const char *line,char *out,size_t n) {
    snprintf(out,n,!held&&tx_bench_claim()?"@IPREP 1\n":"@ERR BUSY\n");
    return true;
}
int main(void){
    char out[256];
#define CHECK(line,expected) do{assert(tx_bench_command(line,out,sizeof(out)));assert(!strcmp(out,expected));}while(0)
    CHECK("IREADY","@IREADY OK 0 11 0 37000 0 0 0 39 0 1 NONE 0\n");
    assert(!rate_calls);
    CHECK("IPREP 1","@IPREP 1\n");assert(rate_calls==1);
    recognize=0;CHECK("IPREP 1","@ERR CHANNEL_0\n");recognize=1;
    recognize=0;CHECK("IPREPC 1","@ERR CHANNEL_0\n");recognize=1;
    secondary=1;CHECK("IPREP 1","@ERR CHANNEL_0\n");secondary=0;
    channel=6;CHECK("IPREP 1","@ERR CHANNEL_0\n");channel=11;
    temperature=-999999;CHECK("IPREP 1","@ERR TEMP_0\n");temperature=80001;
    CHECK("IPREP 1","@ERR TEMP_0\n");temperature=37000;
    counts[1]=1;CHECK("IPREP 1","@ERR CONTROL_QUEUE_0\n");counts[1]=0;
    counts[2]=1;CHECK("IPREP 1","@ERR FRAME_QUEUE_0\n");counts[2]=0;
    timer=1;CHECK("IPREP 1","@ERR TIMER_0\n");timer=0;
    reserved=true;CHECK("IPREP 1","@ERR MODE_0\n");reserved=false;
    busy=true;CHECK("IPREP 1","@ERR SENDING_0\n");busy=false;
    assert(rate_calls==1);
    rate_rc=0x3069;CHECK("IPREP 1","@ERR RATE_3069\n");
    CHECK("IREADY","@IREADY OK 0 11 0 37000 0 0 0 39 0 1 RATE 3069\n");
    held=true;CHECK("IPREP 1","@ERR BUSY\n");CHECK("IREADY","@ERR RESERVED\n");
    assert(rate_calls==2);
    iq_tx_frame_t frame={0};
    iq_tx_submission_t call={-1,-1};
    assert(!tx_bench_submit(&frame,now-1,&call));
    busy=true;assert(!tx_bench_submit(&frame,now,&call));busy=false;
    reserved=true;assert(!tx_bench_submit(&frame,now,&call));reserved=false;
    assert(sends==0 && call.enter_us==-1 && call.return_us==-1);
    assert(tx_bench_submit(&frame,now,&call));
    assert(sends==1 && call.enter_us==now-27 && call.return_us==now);
    send_error=1;assert(!tx_bench_submit(&frame,now,&call));
    assert(sends==2 && call.enter_us==now-27 && call.return_us==now);
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "ready.exe"
    subprocess.run([cc, "-std=c11", probe, "-o", binary], check=True)
    subprocess.run([binary], check=True, timeout=10)
