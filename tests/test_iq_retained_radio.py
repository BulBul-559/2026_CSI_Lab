"""Two offline C dispatchers, one signed LM1 fixture. No SDK or hardware."""

import hmac
import shutil
import subprocess
import zlib

import pytest

from csi_lab.hardware.iq_blocks import Segment, encode
from tools.acceptance import iq_build_mode
from tools.acceptance import iq_build_retained_radio as overlay
from tools.acceptance import iq_dual_build as dual


def test_overlays_share_only_the_private_authority_and_keep_capture_unchanged(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires locally sealed source bundle")
    mode = tmp_path / "fake/firmware/dual"
    mode.mkdir(parents=True)
    for name in (*overlay.FILES, *iq_build_mode.MODULES):
        shutil.copyfile(dual.MODE / name, mode / name)
    original = tmp_path / "fake/main"
    original.mkdir()
    (original / "lab_keys.h").write_text("// No real keys", encoding="ascii")
    (original / "modes.c").write_text(
        "static const uint8_t macs[][6]={{2}};\nstatic const uint8_t external0[6]={2};\n",
        encoding="ascii",
    )
    groups = []
    for app in ("iq", "csi"):
        root = tmp_path / app
        tree = root / "src"
        if app == "csi":
            source, _ = dual.stage(root, "c5", "csi")
            folder = source / "firmware/dual"
            iq_build_mode.apply(source, mode, tmp_path, app)
            unchanged = [folder / "mode_bench.c", folder / "mode_bench.h"]
        else:
            source, _ = dual.stage(
                root, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan="retained"
            )
            folder = source / "main"
            unchanged = [
                tree / "espsoup_iq8/iq8_probe.h",
                tree / "espsoup_iq8/iq8_chain.h",
                folder / "iq_retained.h",
            ]
        before = [p.read_bytes() for p in unchanged]
        overlay.apply(source, tree, mode, tmp_path, app)
        assert [p.read_bytes() for p in unchanged] == before
        if app == "iq":
            code = (folder / "families/c5_c6_c61/receiver.c").read_text(
                encoding="utf-8"
            )
            assert code.index("iq_link_command(") < code.index("iq_retained_command(")
            assert "iq_link_polling() ? 1 : portMAX_DELAY" in code
            assert not (folder / "mode_bench.c").exists()
        cmake = (source / "main/CMakeLists.txt").read_text(encoding="utf-8")
        assert "LAB_IQ_RETAINED_RADIO=1" in cmake and "mbedtls" in cmake
        assert "iq_retained_radio.c" in cmake if app == "iq" else "lm_read.c" in cmake
        evidence = overlay.evidence(folder, mode, app)
        assert (
            "lm_read.c" in evidence
            and not {"mode_auth.h", "lab_keys.h"} & evidence.keys()
        )
        groups.append((folder / "mode_group.id").read_bytes())
        with pytest.raises(ValueError):
            overlay.apply(source, tree, mode, tmp_path, app)
        (folder / "lm_read.c").write_text("tampered")
        with pytest.raises(ValueError):
            overlay.evidence(folder, mode, app)
    assert groups[0] == groups[1] and len(groups[0]) == 32


def _fixture():
    data = bytes((i * 13 + (i >> 9)) & 255 for i in range(358912))
    boot = "1" * 16
    crc = f"{zlib.crc32(data):08x}"
    segment = Segment(
        "session", "run", "731", "item", "seg", "B", boot, 1, len(data), 48
    )
    assert segment.count == 7478 and segment.length(7477 * 48) == 16
    key = f"{boot} 731 {crc}"
    rows = []
    defs = [f'#define KEY "{key}"', f'#define BOOT "{boot}"']

    def record(src, dst, kind, text):
        prefix = bytes.fromhex(f"0200000000{src:02x}0200000000{dst:02x}")
        packet = (
            b"LM1"
            + kind.encode()
            + bytes([0x11 if kind == "Q" else 0x22]) * 12
            + text.encode().ljust(200, b"\x00")
        )
        assert len(packet) == 216
        body = prefix + packet
        rows.append(
            "{" + ",".join(map(str, body + hmac.digest(b"dummy", body, "sha256"))) + "}"
        )

    record(0, 1, "Q", "")
    record(1, 0, "R", "11" * 12)

    def command(label, cmd, reply=None):
        defs.append(f"#define {label} {len(rows)}")
        record(0, 1, "C", cmd)
        if reply:
            record(1, 0, "A", reply + "\n")

    command(
        "HOLD", f"IHOLD {boot} 731", f"@IHOLD 1 {boot} 731 DRAINED 358912 {crc} {crc} 1"
    )
    command(
        "CHECK",
        f"IHCHECK {boot} 731 0 4096",
        f"@IHCHECK 1 {boot} 731 0 4096 {zlib.crc32(data[:4096]):08x}",
    )
    for label, i in (("FIRST", 0), ("MID", 3739), ("LAST", 7477)):
        start = i * 48
        command(
            label,
            f"IHPART {key} {segment.tag.hex()} {i}",
            "@IHPART 1 " + encode(segment, start, data[start : start + 48]).hex(),
        )
    command("FREE", f"IHFREE {key} DISCARD")
    command("ARM", "IARM")
    command("SLOT", "MPREP 1234")
    command("WRONG", f"IHPART {boot} 731 00000000 {segment.tag.hex()} 0")
    command("BOUND", f"IHPART {key} {segment.tag.hex()} 7478")
    command("ZERO", f"IHPART {key} {segment.tag.hex()} 00")
    command("TAG", f"IHPART {key} {segment.tag.hex().upper()} 0")
    command("GET", f"IHGET {key} {segment.tag.hex()} 0")
    defs.append(f"#define OTHER {len(rows)}")
    record(2, 1, "Q", "")
    return (
        "\n".join(defs)
        + "\nstatic const unsigned char cases[][260]={"
        + ",\n".join(rows)
        + "};\n"
    )


@pytest.mark.parametrize("app", ["iq", "csi"])
def test_authenticated_native_readout_and_cleanup(tmp_path, app):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Requires a host C compiler")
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
    (tmp_path / "cases.h").write_text(_fixture())
    (tmp_path / "lm_read.c").write_text(
        overlay.radio_source(dual.MODE, app), encoding="utf-8"
    )
    source = tmp_path / "native.c"
    exe = tmp_path / "native.exe"
    source.write_text(_HARNESS, encoding="utf-8")
    flags = ["-DLAB_CSI_IMAGE=1"] if app == "csi" else []
    subprocess.run(
        [
            cc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Os",
            *flags,
            "-I",
            tmp_path,
            "-I",
            dual.MODE,
            source,
            "-o",
            exe,
        ],
        check=True,
        timeout=30,
    )
    binary = exe.read_bytes()
    assert (
        overlay.MARKERS[app][0] + "/0123456789abcdef0123456789abcdef"
    ).encode() in binary
    for variant in range(1 if app == "csi" else 9):
        subprocess.run([exe, str(variant)], check=True, timeout=5, cwd=tmp_path)


_HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <stdbool.h>
#include <stdlib.h>
#include "cases.h"
#define LAB_IQ_RETAINED_RADIO 1
#define LAB_IQ_RETAINED_BENCH 1
#define CONFIG_IDF_TARGET_ESP32C5 1
#define CONFIG_FREERTOS_UNICORE 1
#define ESP_OK 0
#define WIFI_SECOND_CHAN_NONE 0
#define WIFI_IF_STA 0
#define WIFI_MODE_STA 1
#define WIFI_PS_NONE 0
#define PSA_SUCCESS 0
#define PSA_ALG_HMAC(a) 1
#define PSA_KEY_ATTRIBUTES_INIT 0
#define psa_crypto_init() 0
#define psa_set_key_type(a,b)
#define psa_set_key_usage_flags(a,b)
#define psa_set_key_algorithm(a,b)
#define psa_reset_key_attributes(a) ((void)*(a))
#define psa_import_key(a,b,c,d) 0
#define psa_destroy_key(k) (fault==4)
#define esp_now_register_recv_cb(cb) 0
#define esp_now_unregister_recv_cb() (fault==1)
#define xQueueCreate(n,s) 1
typedef int psa_key_attributes_t,psa_status_t,psa_algorithm_t,mbedtls_svc_key_id_t;
typedef int QueueHandle_t,wifi_second_chan_t;
typedef struct {int channel;} meta_t;
typedef struct {const uint8_t *src_addr,*des_addr;meta_t *rx_ctrl;} esp_now_recv_info_t;
static const uint8_t external0[6]={2},macs[][6]={{2},{2,0,0,0,0,1},{2,0,0,0,0,2}};
static int id,sent,channel=11,queued,fault;
static bool reserved;
static int64_t now=1000;
static int64_t esp_timer_get_time(void){return now;}
static void esp_fill_random(uint8_t *p,size_t n){memset(p,id==1?0x22:0x11,n);}
static int esp_wifi_get_mac(int n,uint8_t *p){memcpy(p,macs[id],6);return 0;}
static int esp_wifi_get_channel(uint8_t *p,int *s){assert(*s==255);*p=channel;*(uint8_t*)s=0;return 0;}
static int esp_now_send(const uint8_t *,const uint8_t *,size_t);
static int xQueueSend(int,void *,int),xQueueReceive(int,void *,int);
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
#ifdef LAB_CSI_IMAGE
static void xQueueReset(int q){queued=0;}
#include "lm_read.c"
#else
static int stops,deinits,starts,phy;
static const uint8_t lmk[16]={0};
typedef struct {int channel,ifidx;bool encrypt;uint8_t peer_addr[6],lmk[16];} esp_now_peer_info_t;
static int esp_now_add_peer(const esp_now_peer_info_t *peer){
    assert(peer->encrypt&&peer->channel==11&&!memcmp(peer->peer_addr,external0,6));
    return fault==7;
}
#define esp_now_init() 0
#define esp_now_set_pmk(p) 0
#define esp_now_deinit() (++deinits,fault==2)
#define esp_wifi_stop() (++stops,(stops==2 && fault==3))
#define esp_wifi_set_promiscuous(v) ((int)(v))
#define esp_wifi_set_mode(n) ((n)!=WIFI_MODE_STA)
#define esp_wifi_start() (++starts,fault==6)
#define esp_wifi_set_ps(p) ((p)!=WIFI_PS_NONE)
#define esp_wifi_set_channel(c,s) ((c)!=11||(s)!=WIFI_SECOND_CHAN_NONE)
void phy_pbus_workmode(void){++phy;}
static uint32_t esp_rom_crc32_le(uint32_t seed,const uint8_t *p,uint32_t n) {
    uint32_t c=~seed;
    while(n--){
        c^=*p++;
        for(unsigned b=0;b<8;b++)c=(c>>1)^((c&1u)?0xedb88320u:0u);
    }
    return ~c;
}
#include "iq_retained_radio.c"
#endif
bool lab_mode_reserved(void){return reserved;}
bool lab_mode_command(const char *cmd,bool idle,char *out,size_t n){
    assert(!strcmp(cmd,"MINFO"));
    snprintf(out,n,"@MODE 1 02000000000%d " BOOT " %s pending-fields valid %d\n",id,id?"iq":"csi",idle);
    return true;
}
static incoming_t event;
static int current;
static int xQueueSend(int q,void *m,int ms){assert(!queued);memcpy(&event,m,sizeof(event));queued=1;return 1;}
static int xQueueReceive(int q,void *m,int ms){
    if(!queued){now+=10000;return 0;}
    memcpy(m,&event,sizeof(event));queued=0;return 1;
}
static void receive(int row,int ch,int corrupt){
    packet_t p;memcpy(&p,cases[row]+12,sizeof(p));
    if(corrupt)p.tag[0]^=1;
    meta_t meta={ch};
    esp_now_recv_info_t info={cases[row],cases[row]+6,&meta};
    receive_mode(&info,(uint8_t*)&p,sizeof(p));
}
static int esp_now_send(const uint8_t *peer,const uint8_t *data,size_t n){
    assert(n==248 && !memcmp(peer,macs[!id],6));sent++;
    const packet_t *p=(const packet_t*)data;
    int row=p->kind=='Q'?0:p->kind=='R'?1:current+(p->kind=='A');
    assert(!memcmp(data,cases[row]+12,n));
    if(!id)receive(row+1,11,0);
    return 0;
}
static const int requests[]={HOLD,CHECK,FIRST,MID,LAST};
#ifdef LAB_CSI_IMAGE
int main(void){
    id=0;mode_bench_init();assert(radio.ready);
    char line[192],result[256],expected[256];
    for(unsigned i=0;i<sizeof(requests)/sizeof(*requests);i++){
        current=requests[i];
        snprintf(line,sizeof(line),"WBR " BOOT " 020000000001 %s",(const char*)cases[current]+28);
        snprintf(expected,sizeof(expected),"@WBR 020000000001 %s",(const char*)cases[current+1]+28);
        mode_bench_bridge(line,result,sizeof(result));
        assert(!strcmp(result,expected));
    }
    int before=sent;
    mode_bench_bridge("WBR " BOOT " 020000000001 MPREP 1234",result,sizeof(result));
    mode_bench_bridge("WBR " BOOT " 020000000001 IHFREE " KEY " DISCARD",result,sizeof(result));
    mode_bench_bridge("WBR " BOOT " 020000000001 IHGET " KEY,result,sizeof(result));
    assert(before==sent);
}
#else
static iq_retained_t hold;
static uint8_t data[IQ_RETAINED_BYTES];
static const char *reply;
static void emit(const char *s){assert(reply&&!strcmp(reply,s));reply=NULL;}
static void cmd(const char *line,const char *want){
    reply=want;assert(iq_link_command(&hold,line,emit));assert(!reply);
}
static void incoming(int row,unsigned expected){
    int before=sent;current=row;
    receive(row,11,0);iq_link_poll(&hold);assert(sent==before+(int)expected);
}
#define LINK "IHLINK " KEY " 020000000000 30000"
#define OFF "IHOFF " KEY
#define RELEASE "IHFREE " KEY " SAVED"
int main(int argc,char **argv){
    id=1;fault=atoi(argv[1]);
    for(unsigned i=0;i<sizeof(data);i++)data[i]=(uint8_t)(i*13+(i>>9));
    cmd(LINK,"ERR IHLINK\n");
    assert(iq_retained_take(&hold,BOOT,731,data,sizeof(data),link_crc(data,sizeof(data)),true,true));
    cmd("IHLINK " KEY " 020000000001 30000","ERR IHLINK\n");
    cmd("IHLINK " KEY " 020000000000 30001","ERR IHLINK\n");
    cmd("IHLINK " KEY " 020000000000 999","ERR IHLINK\n");
    reserved=true;cmd(LINK,"ERR IHLINK\n");reserved=false;
    data[100]^=1;cmd(LINK,"ERR IHLINK\n");data[100]^=1;
    assert(!phy&&!starts&&!iq_link_live());
    if(fault==6||fault==7){
        cmd(LINK,"ERR IHLINK RESTORE\n");cmd(OFF,"ERR IHOFF CLEANUP\n");
        cmd(RELEASE,"ERR IHOFF REQUIRED\n");assert(!radio.ready&&!sent&&intact(&hold));return 0;
    }
    cmd(LINK,"@IHLINK 1 " KEY " 020000000000 30000 READY\n");
    assert(iq_link_live()&&phy==1&&starts==1);
    cmd(LINK,"ERR IHLINK\n");cmd(RELEASE,"ERR IHOFF REQUIRED\n");
    receive(0,1,0);assert(!queued);
    receive(0,11,1);iq_link_poll(&hold);assert(!sent);
    incoming(OTHER,0);incoming(HOLD,0);incoming(0,1);now+=500000;incoming(HOLD,0);
    for(unsigned i=0;i<sizeof(requests)/sizeof(*requests);i++){
        incoming(0,1);incoming(requests[i],1);incoming(requests[i],0);
    }
    int bad[]={SLOT,ARM,FREE,GET,WRONG,BOUND,ZERO,TAG};
    for(unsigned i=0;i<sizeof(bad)/sizeof(*bad);i++){incoming(0,1);incoming(bad[i],0);}
    data[700]^=1;incoming(0,1);incoming(FIRST,0);data[700]^=1;
    if(fault==5){now+=30000000;iq_link_poll(&hold);assert(!iq_link_polling());}
    if(fault==8){reserved=true;iq_link_poll(&hold);assert(!iq_link_polling());reserved=false;}
    cmd(RELEASE,"ERR IHOFF REQUIRED\n");
    if(fault>=1&&fault<=4){
        cmd(OFF,"ERR IHOFF CLEANUP\n");cmd(RELEASE,"ERR IHOFF REQUIRED\n");
    }else{
        cmd(OFF,"@IHOFF 1 " KEY "\n");
        assert(!iq_link_command(&hold,RELEASE,emit));
    }
    cmd(LINK,"ERR IHLINK\n");incoming(0,0);
    assert(!iq_link_live()&&deinits==1&&stops==2&&intact(&hold));
}
#endif
"""
