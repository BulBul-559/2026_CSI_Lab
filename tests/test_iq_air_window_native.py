"""Host C and synthetic LM1 tests. No ESP-IDF, key files or radio."""

import hmac
import shutil
import struct
import subprocess
import zlib

import pytest

from csi_lab.hardware import iq_air_window
from csi_lab.hardware.iq_blocks import BlockAssembler, EndReceipt, Segment, encode
from tools.acceptance import iq_build_air_window as overlay
from tools.acceptance import iq_build_mode
from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_dual_build import MODE


def fixed_window():
    """Public, synthetic host/device fixture including the variable last frame."""
    data = bytes((13 * i + (i >> 9)) & 255 for i in range(358912))
    seg = Segment(
        "session", "run", "731", "item", "16cee216", "B", "1" * 16, 1, len(data), 160
    )
    prefix = f"IHWINDOW {seg.boot} 731 {zlib.crc32(data):08x} {seg.tag.hex()}"
    return data, seg, prefix


def test_opt_in_stage_keeps_legacy_lm1_and_group(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires local source bundle")
    mode = tmp_path / "mock/firmware/dual"
    mode.mkdir(parents=True)
    for name in (*overlay.FILES, *overlay.radio.FILES, *iq_build_mode.MODULES):
        shutil.copyfile(MODE / name, mode / name)
    original = tmp_path / "mock/main"
    original.mkdir()
    (original / "lab_keys.h").write_text("// No keys")
    (original / "modes.c").write_text(
        "static const uint8_t macs[][6]={{2}};\nstatic const uint8_t external0[6]={2};\n"
    )
    for app in ("iq", "csi"):
        root = tmp_path / app
        tree = root / "src"
        if app == "csi":
            source, _ = dual.stage(root, "c5", app)
            folder = source / "firmware/dual"
            iq_build_mode.apply(source, mode, tmp_path, app)
        else:
            source, _ = dual.stage(
                root, "c5", app, sync_bench=True, iram_drain=True, tail_plan="retained"
            )
            folder = source / "main"
        overlay.radio.apply(source, tree, mode, tmp_path, app)
        before = overlay.radio.evidence(folder, mode, app)
        overlay.apply(source, tree, mode, tmp_path, app)
        assert overlay.radio.evidence(folder, mode, app) == before
        assert "iw_lm.c" in overlay.evidence(folder, mode, app)
        config = (source / "main/CMakeLists.txt").read_text(encoding="utf-8")
        assert "LAB_IQ_AIR_WINDOW=1" in config
        assert ("iw_leaf.c" if app == "iq" else "iw_lm.c") in config
        if app == "csi":
            assert "iqw_emit_pending(emit)" in (source / "main/modes.c").read_text(
                encoding="utf-8"
            )
        with pytest.raises(FileExistsError):
            overlay.apply(source, tree, mode, tmp_path, app)
        (folder / "iw_lm.c").write_text("changed")
        with pytest.raises(ValueError):
            overlay.evidence(folder, mode, app)


_CRC = r"""
static uint32_t checksum(uint32_t seed,const uint8_t *p,uint32_t n) {
    uint32_t c=~seed;
    while(n--){
        c^=*p++;
        for(unsigned b=0;b<8;b++)c=(c>>1)^((c&1u)?0xedb88320u:0u);
    }
    return ~c;
}
"""


def _signed_cases():
    data, seg, prefix = fixed_window()
    rows = []

    def sign(src, kind, body):
        pair = bytes.fromhex(f"02000000000{src}02000000000{1 - src}")
        msg = (
            pair
            + b"LM1"
            + kind.encode()
            + bytes([0x11 if kind == "Q" else 0x22]) * 12
            + body.ljust(200, b"\0")
        )
        assert len(msg) == 228
        rows.append(
            "{"
            + ",".join(map(str, msg + hmac.digest(b"synthetic", msg, "sha256")))
            + "}"
        )

    sign(0, "Q", b"")
    sign(1, "R", b"11" * 12)
    sign(0, "C", (prefix + " 2240 000f").encode())
    for index in range(2240, 2244):
        pos = 160 * index
        sign(1, "D", encode(seg, pos, data[pos : pos + 160]))
    for mask in (15, 13):
        sign(
            1,
            "E",
            struct.pack(
                "<4s16sIIIII16s",
                b"IWE1",
                seg.tag,
                2240,
                15,
                mask,
                731,
                zlib.crc32(data),
                seg.boot.encode(),
            ),
        )
    return "static const uint8_t cases[][260]={" + ",\n".join(rows) + "};\n"


@pytest.mark.parametrize("app", ["csi", "iq"])
def test_lm1_window_callbacks_and_verified_terminal(tmp_path, app):
    for name in (
        "esp_now.h",
        "esp_random.h",
        "esp_timer.h",
        "esp_wifi.h",
        "esp_rom_crc.h",
        "lab_keys.h",
        "mode_peers.h",
        "mode_auth.h",
        "freertos/FreeRTOS.h",
        "freertos/queue.h",
        "psa/crypto.h",
        "sdkconfig.h",
    ):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    (tmp_path / "iq_link_group.h").write_text(
        '#define IQ_LINK_GROUP "0123456789abcdef0123456789abcdef"\n'
    )
    (tmp_path / "cases.h").write_text(_signed_cases())
    for name, content in overlay._expected(MODE, app).items():
        (tmp_path / name).write_bytes(content)
    role = "#define LAB_CSI_IMAGE 1\n" if app == "csi" else ""
    exe = _compile(tmp_path, role + _TRANSPORT.replace("CRC_FN", _CRC))
    for markers in (overlay.MARKERS, overlay.radio.MARKERS):
        assert (
            markers[app][0] + "/0123456789abcdef0123456789abcdef"
        ).encode() in exe.read_bytes()
    for fault in range(6):
        subprocess.run([exe, str(fault)], cwd=tmp_path, check=True, timeout=5)


_TRANSPORT = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "cases.h"
#define LAB_IQ_RETAINED_RADIO 1
#define LAB_IQ_AIR_WINDOW 1
#define LAB_IQ_RETAINED_BENCH 1
#define CONFIG_IDF_TARGET_ESP32C5 1
#define CONFIG_FREERTOS_UNICORE 1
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
#define psa_reset_key_attributes(a) ((void)*(a))
#define psa_import_key(a,b,c,d) 0
#define psa_destroy_key(k) 0
#define esp_now_register_recv_cb(cb) 0
#define esp_now_unregister_recv_cb() 0
#define xQueueCreate(n,s) ((n)==1?2:1)
typedef int psa_key_attributes_t,psa_status_t,psa_algorithm_t,mbedtls_svc_key_id_t;
typedef int QueueHandle_t,wifi_second_chan_t;
typedef struct {int channel;} meta_t;
typedef struct {const uint8_t *src_addr,*des_addr;meta_t *rx_ctrl;} esp_now_recv_info_t;
static const uint8_t external0[6]={2},macs[][6]={{2},{2,0,0,0,0,1},{2,0,0,0,0,2}};
static int id,fault,sent;
static int64_t now=1000;
static int64_t esp_timer_get_time(void){return now;}
static void esp_fill_random(uint8_t *p,size_t n){memset(p,id?0x22:0x11,n);}
static int esp_wifi_get_mac(int n,uint8_t *p){memcpy(p,macs[id],6);return 0;}
static int esp_wifi_get_channel(uint8_t *p,int *s){*p=11;*(uint8_t*)s=0;return 0;}
static int esp_now_send(const uint8_t *,const uint8_t *,size_t);
static int xQueueSend(int,void *,int),xQueueReceive(int,void *,int);
static int psa_mac_compute(int key,int alg,const uint8_t *msg,size_t n,uint8_t *tag,size_t cap,size_t *out){
    assert(n==228&&cap==32);
    for(unsigned i=0;i<sizeof(cases)/sizeof(*cases);i++){
        if(!memcmp(msg,cases[i],228)){memcpy(tag,cases[i]+228,32);*out=32;return 0;}
    }
    return -1;
}
static int psa_mac_verify(int key,int alg,const uint8_t *msg,size_t n,const uint8_t *tag,size_t cap){
    uint8_t check[32];size_t out;
    return psa_mac_compute(key,alg,msg,n,check,cap,&out)||memcmp(tag,check,32);
}
CRC_FN
#define esp_rom_crc32_le checksum
static int head,tail,ack=-1;
#ifdef LAB_CSI_IMAGE
static void xQueueReset(int q){head=tail=0;}
#include "iw_lm.c"
#else
#define WIFI_MODE_STA 1
#define WIFI_PS_NONE 0
#define ESP_NOW_SEND_SUCCESS 0
#define esp_now_register_send_cb(cb) 0
#define esp_now_unregister_send_cb() (fault==5)
typedef int esp_now_send_status_t;
typedef struct {const uint8_t *des_addr;} esp_now_send_info_t;
typedef struct {int channel,ifidx;bool encrypt;uint8_t peer_addr[6],lmk[16];} esp_now_peer_info_t;
static const uint8_t lmk[16]={0};
#define esp_now_add_peer(p) (!(p)->encrypt)
#define esp_now_init() 0
#define esp_now_set_pmk(p) 0
#define esp_now_deinit() 0
#define esp_wifi_stop() 0
#define esp_wifi_set_promiscuous(v) ((int)(v))
#define esp_wifi_set_mode(n) 0
#define esp_wifi_start() 0
#define esp_wifi_set_ps(p) 0
#define esp_wifi_set_channel(c,s) 0
void phy_pbus_workmode(void){}
#include "iw_leaf.c"
#endif
bool lab_mode_reserved(void){return false;}
bool lab_mode_command(const char *cmd,bool idle,char *out,size_t n){
    assert(!strcmp(cmd,"MINFO"));
    snprintf(out,n,"@MODE 1 02000000000%d 1111111111111111 %s fields valid %d\n",id,id?"iq":"csi",idle);
    return true;
}
static incoming_t q[24];
static int xQueueSend(int queue,void *event,int ticks){
    if(queue==2){assert(ack<0);ack=*(uint8_t*)event;return 1;}
    assert(tail<24);memcpy(&q[tail++],event,sizeof(q[0]));return 1;
}
static int xQueueReceive(int queue,void *event,int ticks){
    now+=1000;
    if(queue==2){
        if(ack<0)return 0;
        *(uint8_t*)event=(uint8_t)ack;ack=-1;return 1;
    }
    if(head==tail)return 0;
    memcpy(event,&q[head++],sizeof(q[0]));return 1;
}
static void receive(unsigned i,bool corrupt){
    packet_t p;memcpy(&p,cases[i]+12,sizeof(p));
    if(corrupt)p.tag[0]^=1;
    meta_t meta={11};
    esp_now_recv_info_t info={cases[i],cases[i]+6,&meta};
    receive_mode(&info,(uint8_t*)&p,sizeof(p));
}
#ifdef LAB_CSI_IMAGE
static int esp_now_send(const uint8_t *peer,const uint8_t *data,size_t n){
    assert(!memcmp(peer,macs[1],6)&&n==248);
    assert(!memcmp(data,cases[sent?2:0]+12,n));
    if(!sent++)receive(1,false);
    else{
        receive(6,false);receive(3,false);receive(5,false);receive(3,false);
        if(fault!=1)receive(4,fault==2);
        if(fault!=3)receive(fault==4?8:7,fault==5);
    }
    return 0;
}
static unsigned mask,delivered,count;
static void consume(const void *data,int n){
    for(unsigned i=0;i<4;++i){
        if(!(mask&(1u<<i))||(delivered&(1u<<i)))continue;
        assert(n==(i==3?68:196)&&!memcmp(data,cases[3+i]+28,(size_t)n));
        delivered|=1u<<i;
        count+=(unsigned)n;return;
    }
    assert(0);
}
int main(int argc,char **argv){
    fault=atoi(argv[1]);
    mode_bench_init();assert(radio.ready);
    char line[192],out[256],expected[256];
    snprintf(line,sizeof(line),"WBR 1111111111111111 020000000001 %.96s",(const char*)cases[2]+28);
    mode_bench_bridge(line,out,sizeof(out));
    mask=(fault==1||fault==2||fault==4)?13:15;
    const char *status=fault==3||fault==5?"NOEND":mask==15?"OK":"GAPS";
    snprintf(expected,sizeof(expected),"@WBR 020000000001 @IHWINDOW 1 e8a3b8ae1826e3dbddc141e0ce7a01c0 2240 000f %04x %u %s\n",
             mask,mask==15?656:460,status);
    assert(!strcmp(out,expected)&&sent==2);
    iqw_emit_pending(consume);assert(delivered==mask&&count==(mask==15?656u:460u));
    iqw_emit_pending(consume);
}
#else
static int esp_now_send(const uint8_t *peer,const uint8_t *data,size_t n){
    assert(!memcmp(peer,macs[0],6)&&n==248);
    int row=sent==0?1:sent==5&&fault==1?8:sent+2;
    assert(!memcmp(data,cases[row]+12,n));sent++;
    esp_now_send_info_t info={peer};
    if(fault==2&&row==4)return 0;
    if(fault==3&&row==4)now+=31000000;
    iqw_sent(&info,fault==1&&row==4);
    return 0;
}
static uint8_t data[358912];
static char response[128];
static void emit(const char *s){snprintf(response,sizeof(response),"%s",s);}
int main(int argc,char **argv){
    fault=atoi(argv[1]);id=1;
    for(unsigned i=0;i<sizeof(data);i++)data[i]=(uint8_t)(13*i+(i>>9));
    iq_retained_t h={0};
    assert(iq_retained_take(&h,"1111111111111111",731,data,sizeof(data),0x16cee216,true,true));
    assert(iq_link_command(&h,"IHLINK 1111111111111111 731 16cee216 020000000000 30000",emit)&&iq_link_live());
    receive(0,false);iq_link_poll(&h);assert(sent==1);
    if(fault==4)data[80]^=1;
    receive(2,false);iq_link_poll(&h);
    if(fault==4)data[80]^=1;
    int expected=fault==2||fault==3?3:fault==4?1:6;
    assert(sent==expected);
    receive(2,false);iq_link_poll(&h);assert(sent==expected);
    assert(iq_link_command(&h,"IHOFF 1111111111111111 731 16cee216",emit));
    assert(!strcmp(response,fault==5?"ERR IHOFF CLEANUP\n":"@IHOFF 1 1111111111111111 731 16cee216\n"));
    assert(intact(&h)&&!iq_link_live());
}
#endif
"""


def _compile(tmp_path, source):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Host C compiler required")
    path = tmp_path / "native.c"
    exe = tmp_path / "native.exe"
    path.write_text(source, encoding="utf-8")
    subprocess.run(
        [
            cc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Os",
            "-I",
            tmp_path,
            "-I",
            MODE,
            path,
            "-o",
            exe,
        ],
        check=True,
        timeout=30,
    )
    return exe


def test_iqb1_every_frame_and_bounded_repair(tmp_path):
    data, seg, prefix = fixed_window()
    exe = _compile(
        tmp_path,
        '#include <assert.h>\n#include <stdio.h>\n#include "iq_air_window.h"\n'
        + f'#define CMD "{prefix} "\n'
        + _CRC
        + r"""
static uint8_t samples[IQW_BYTES];
static iqw_window_t w;
static uint8_t d[IQW_BODY],e[IQW_BODY];
int main(void){
    for(unsigned i=0;i<sizeof(samples);++i)samples[i]=(uint8_t)(13*i+(i>>9));
    FILE *f=fopen("actual.bin","wb");assert(f);
    FILE *transcript=fopen("responses.txt","wb");assert(transcript);
    for(unsigned first=0;first<IQW_COUNT;first+=16){
        char s[98];
        unsigned mask=first==2240?15:65535;
        snprintf(s,sizeof(s),CMD "%u %04x",first,mask);
        memset(&w,0,sizeof(w));
        assert(iqw_parse(s,&w.req));
        assert(w.req.first==first&&w.req.mask==mask&&w.req.round==731);
        assert(w.req.crc==checksum(0,samples,sizeof(samples)));
        for(int i=15;i>=0;--i){
            if(!(mask&(1u<<i)))continue;
            assert(iqw_data(&w.req,first+i,samples,checksum,d));
            assert(iqw_receive(&w,'D',d,checksum));
            assert(iqw_receive(&w,'D',d,checksum));
        }
        assert(!strcmp(iqw_status(&w),"NOEND"));
        assert(iqw_end(&w.req,mask,e)&&iqw_receive(&w,'E',e,checksum));
        assert(!strcmp(iqw_status(&w),"OK"));
        assert(iqw_bytes(&w)==(mask==15?656u:3136u));
        fprintf(transcript,"%s\n@IHWINDOW 1 %s %u %04x %04x %u %s\n",s,w.req.tag_hex,
                first,mask,(unsigned)w.seen,iqw_bytes(&w),iqw_status(&w));
        for(unsigned i=0;i<16;++i)if(mask&(1u<<i)){
            unsigned n=36+iqw_length(first+i);assert(fwrite(w.frames[i],1,n,f)==n);
        }
    }
    assert(!fclose(f)&&!fclose(transcript));
    const char *bad[]={"IHWINDOW","",CMD "-1 0001",CMD "1 0001",CMD "00 0001",
        CMD "0 0000",CMD "0 10000",CMD "0 FFFF",CMD "0 0",CMD "0 01 0",
        CMD "0 0001 ",CMD "2240 0010",CMD "2256 0001",CMD "4294967296 0001",
        "IHWINDOW 1111111111111111 2147483648 00000000 00000000000000000000000000000000 0 0001"};
    for(unsigned j=0;j<sizeof(bad)/sizeof(*bad);++j)assert(!iqw_parse(bad[j],&w.req));
    w=(iqw_window_t){0};
    assert(iqw_parse(CMD "16 8005",&w.req));
    assert(!iqw_data(&w.req,17,samples,checksum,d));
    assert(!iqw_end(&w.req,0xffff,e));
    assert(iqw_data(&w.req,31,samples,checksum,d)&&iqw_receive(&w,'D',d,checksum));
    assert(iqw_data(&w.req,16,samples,checksum,d)&&iqw_receive(&w,'D',d,checksum));
    assert(iqw_end(&w.req,5,e)&&iqw_receive(&w,'E',e,checksum));
    assert(!strcmp(iqw_status(&w),"GAPS")&&w.seen==1&&iqw_bytes(&w)==196);
    assert(!iqw_receive(&w,'D',d,checksum));
    for(unsigned j=0;j<IQW_BODY;++j){
        w=(iqw_window_t){0};
        assert(iqw_parse(CMD "2240 0008",&w.req));
        assert(iqw_data(&w.req,2243,samples,checksum,d));d[j]^=1;
        assert(!iqw_receive(&w,'D',d,checksum)&&!iqw_status(&w)&&!iqw_bytes(&w));
        w.invalid=false;
        assert(iqw_end(&w.req,8,e));e[j]^=1;
        assert(!iqw_receive(&w,'E',e,checksum)&&!iqw_status(&w));
    }
    w=(iqw_window_t){0};assert(iqw_parse(CMD "2240 0008",&w.req));
    assert(iqw_data(&w.req,2243,samples,checksum,d)&&iqw_receive(&w,'D',d,checksum));
    samples[IQW_BYTES-1]^=1;
    assert(iqw_data(&w.req,2243,samples,checksum,d)&&!iqw_receive(&w,'D',d,checksum));
    assert(w.invalid&&!iqw_status(&w)&&!iqw_bytes(&w));
}
""",
    )
    subprocess.run([exe], cwd=tmp_path, check=True, timeout=10)
    assert (tmp_path / "actual.bin").read_bytes() == b"".join(
        encode(seg, i, data[i : i + 160]) for i in range(0, len(data), 160)
    )
    transcript = iter((tmp_path / "responses.txt").read_text().splitlines())

    def query(line):
        assert line == next(transcript)
        return next(transcript)

    assembler = BlockAssembler(seg)
    evidence = {}
    with (tmp_path / "actual.bin").open("rb") as actual:
        iq_air_window.download(
            seg,
            assembler,
            query=query,
            read=lambda n: actual.read(min(97, n)),
            check=lambda: None,
            evidence=evidence,
        )
        assert not actual.read() and next(transcript, None) is None
    assert len(evidence["windows"]) == 141 and not evidence["extra_requests"]
    assert assembler.verified(EndReceipt(seg.tag, len(data), zlib.crc32(data))) == data
