"""Host-only C5 snapshot ownership / UART tests. Never invoke ESP-IDF."""

import shutil
import subprocess
import zlib

import pytest

from csi_lab.hardware import iq_blocks
from tools.acceptance import iq_build_retained as retained
from tools.acceptance import iq_dual_build as dual


def _run(tmp_path, source):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Requires a host C compiler")
    program = tmp_path / "test.c"
    exe = tmp_path / "test.exe"
    program.write_text(source, encoding="utf-8")
    subprocess.run(
        [
            cc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            dual.MODE,
            program,
            "-o",
            exe,
        ],
        check=True,
        timeout=30,
    )
    subprocess.run([exe], cwd=tmp_path, check=True, timeout=10)


def test_ihget_matches_iqb1_and_keeps_the_only_buffer(tmp_path):
    data = bytes((i * 31 + (i >> 12)) & 255 for i in range(358912))
    segment = iq_blocks.Segment(
        "session",
        "run",
        "731",
        "item",
        "snapshot",
        "C5",
        "0123456789abcdef",
        1,
        len(data),
        4096,
    )
    assert segment.count == 88 and segment.length(87 * 4096) == 2560
    source = r"""
#include <assert.h>
#include "iq_retained.h"
#define BOOT "0123456789abcdef"
#define TAG "TAG_TEXT"
#define CRC "CRC_TEXT"
#define GET "IHGET " BOOT " 731 " CRC " "
#define CMD GET TAG " "
static FILE *output;
static iq_retained_t hold;
static unsigned writes,errors,fail_at;
static uint32_t update(uint32_t seed,const uint8_t *p,uint32_t n) {
    uint32_t c=~seed;
    while(n--){
        c^=*p++;
        for(unsigned b=0;b<8;b++) c=(c>>1)^((c&1u)?0xedb88320u:0u);
    }
    return ~c;
}
static bool send_frame(const void *data,size_t bytes){
    ++writes;
    if(writes==fail_at) return false;
    if(!output) return true;
    assert(fwrite(data,1,bytes,output)==bytes);
    return true;
}
static void error(const char *s){
    assert(!strcmp(s,"ERR IHGET\n"));
    ++errors;
}
static void query(const char *line,unsigned packets,unsigned rejected){
    errors=writes=0;
    assert(iq_retained_get(&hold,line,update,send_frame,error));
    assert(errors==rejected && writes==packets);
}
int main(void){
    assert(!iq_retained_get(&hold,"IHOLD " BOOT " 731",update,send_frame,error));
    query(CMD "0",0,1);
    uint8_t *samples=malloc(IQ_RETAINED_BYTES+64);
    assert(samples);
    for(unsigned i=0;i<IQ_RETAINED_BYTES;i++) samples[i]=(uint8_t)(31u*i+(i>>12));
    uint32_t crc=update(0,samples,IQ_RETAINED_BYTES);
    assert(iq_retained_take(&hold,BOOT,731,samples,IQ_RETAINED_BYTES,crc,true,false));
    const char *invalid[]={
        "IHGET","IHGETX",GET,GET TAG,GET TAG "0 0",GET "a 0",
        "IHGET 0123456789abcdee 731 " CRC " " TAG " 0",
        "IHGET " BOOT " 0731 " CRC " " TAG " 0",
        "IHGET " BOOT " 730 " CRC " " TAG " 0",
        "IHGET " BOOT " 731 deadbeef " TAG " 0",
        GET "0123456789ABCDEF0123456789abcdef 0",
        GET "z123456789abcdef0123456789abcdef 0",
        CMD,CMD "+1",CMD "-1",CMD "00",CMD "087",CMD " 1",CMD "0 ",
        CMD "87 1",CMD "88",CMD "4294967295",CMD "4294967296",
    };
    for(unsigned i=0;i<sizeof(invalid)/sizeof(*invalid);i++) query(invalid[i],0,1);
    // UART interruptions leave the PARTIAL source readable. In particular,
    // a failed header never starts a payload, nor emits an ASCII trailer.
    fail_at=1; query(CMD "87",1,0);
    fail_at=2; query(CMD "42",2,0);
    fail_at=0;
    output=fopen("frames.bin","wb");
    assert(output);
    for(unsigned i=0;i<88;i++){
        char line[96];
        snprintf(line,sizeof(line),CMD "%u",i);
        query(line,2,0);
    }
    query(CMD "42",2,0);
    query(CMD "0",2,0);
    assert(!fclose(output));
    assert(!hold.uart_done && hold.crc==crc && hold.data==samples);
    assert(iq_retained_identity(&hold,BOOT,731));
    assert(update(0,samples,IQ_RETAINED_BYTES)==crc);
    free(samples);
}
"""
    _run(
        tmp_path,
        source.replace("TAG_TEXT", segment.tag.hex()).replace(
            "CRC_TEXT", f"{zlib.crc32(data):08x}"
        ),
    )
    frames = [
        iq_blocks.encode(segment, offset, data[offset : offset + segment.payload])
        for offset in range(0, len(data), segment.payload)
    ]
    assert (tmp_path / "frames.bin").read_bytes() == b"".join(
        [*frames, frames[42], frames[0]]
    )


def test_native_identity_integrity_range_and_explicit_release(tmp_path):
    _run(
        tmp_path,
        r"""
#include <assert.h>
#include "iq_retained.h"
#define BOOT "0123456789abcdef"
#define KEY BOOT " 731"
static iq_retained_t hold;
static unsigned calls, replies;
static const char *want;
// Test double makes range accesses and changes to either end observable.
static uint32_t checksum(const uint8_t *p, uint32_t n) {
    assert(n && p>=hold.data && p+n<=hold.data+IQ_RETAINED_BYTES);
    ++calls;
    return (uint32_t)p[0]<<8 | p[n-1];
}
static void emit(const char *s) {
    ++replies;
    assert(want && strcmp(s,want)==0);
}
static void check(const char *cmd,const char *response) {
    want=response;
    unsigned before=replies;
    assert(iq_retained_command(&hold,cmd,checksum,emit));
    assert(replies==before+1);
}
int main(void) {
    const size_t size=IQ_RETAINED_BYTES;
    assert(size==358912);
    uint8_t *samples=calloc(1,size+100);
    assert(samples);
    samples[0]=0xab; samples[size-1]=0xcd; samples[size]=0xfe;
    check("IHOLD " KEY,"ERR IH EMPTY\n");
    assert(!iq_retained_command(&hold,"IARM",checksum,emit));
    assert(!iq_retained_take(&hold,"bad",731,samples,size,0,true,true));
    assert(!iq_retained_take(&hold,BOOT,0,samples,size,0,true,true));
    assert(!iq_retained_take(&hold,BOOT,731,samples,size-2,0,true,true));
    assert(!iq_retained_take(&hold,BOOT,731,samples,size,0,false,true));
    assert(!iq_retained_busy(&hold));
    assert(iq_retained_take(&hold,BOOT,731,samples,size,0xabcd,true,true));
    assert(!iq_retained_take(&hold,BOOT,999,samples,size,0,true,true));
    assert(hold.data==samples);
    iq_retained_status_t status;
    uint32_t result;
    assert(!iq_retained_status(&hold,BOOT,732,checksum,&status) && !status.intact);
    assert(!iq_retained_block_crc(&hold,"",731,0,2,checksum,&result));
    assert(!iq_retained_block_crc(&hold,BOOT,731,UINT32_MAX-1,2,checksum,&result));
    check("IHOLD " BOOT " 0731","ERR IH ARG\n");
    check("IHOLD 0123456789abcdee 731","ERR IH ARG\n");
    check("IHOLD " KEY " ","ERR IH ARG\n");
    check("IHFREE " KEY " 0000abcd","ERR IH ARG\n");
    check("IHFREE " KEY " 0000abcd SAVEDX","ERR IH ARG\n");
    check("IHFREE " KEY " 0000abce DISCARD","ERR IH ARG\n");
    check("IHFREE " BOOT " 730 0000abcd DISCARD","ERR IH ARG\n");
    const char *bad[]={"1 2","-1 2","00 4","0 0","0 3","0 4098","0 4 ",
                       " 0 4","358912 2","358910 4","4294967294 4","4294967296 2",
                       "0 4294967298","0","0 2 2","0 +2"};
    for(unsigned i=0;i<sizeof(bad)/sizeof(*bad);++i){
        char cmd[100];
        snprintf(cmd,sizeof(cmd),"IHCHECK " KEY " %s",bad[i]);
        check(cmd,"ERR IH RANGE\n");
    }
    assert(!calls);
    check("IHOLD " KEY,"@IHOLD 1 " KEY " DRAINED 358912 0000abcd 0000abcd 1\n");
    check("IHCHECK " KEY " 0 4096","@IHCHECK 1 " KEY " 0 4096 0000ab00\n");
    check("IHCHECK " KEY " 358910 2","@IHCHECK 1 " KEY " 358910 2 000000cd\n");
    assert(calls==3 && hold.data==samples);
    samples[size-1]=0xef;
    check("IHOLD " KEY,"@IHOLD 1 " KEY " CHANGED 358912 0000abcd 0000abef 1\n");
    check("IHFREE " KEY " 0000abcd SAVED","ERR IH UNSAVED\n");
    assert(iq_retained_busy(&hold));
    check("IHFREE " KEY " 0000abcd DISCARD","@IHFREE 1 " KEY " 0000abcd DISCARDED\n");
    check("IHFREE " KEY " 0000abcd DISCARD","ERR IH EMPTY\n");
    assert(!iq_retained_busy(&hold));
}
""",
    )


def _stage(base, tail):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires locally sealed source bundle")
    source, _ = dual.stage(
        base, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan=tail
    )
    return source, base / "src"


def test_retention_staging_is_opt_in_and_rejects_other_plans(tmp_path):
    source, tree = _stage(tmp_path, "trace")
    with pytest.raises(ValueError, match="priority2"):
        retained.apply(source, tree, dual.MODE)
    assert not (source / "main/iq_retained.h").exists()
    with pytest.raises(ValueError, match="isolated"):
        retained.apply(tmp_path, tree, dual.MODE)


@pytest.mark.parametrize("variant", ["priority", "first"])
def test_native_staged_wire_order_cleanup_and_interlocks(tmp_path, variant):
    source, tree = _stage(tmp_path, variant)
    main = source / "main"
    probe = tree / "espsoup_iq8/iq8_probe.h"
    rx = main / "families/c5_c6_c61/receiver.c"
    original = probe.read_text(encoding="utf-8")
    chain = tree / "espsoup_iq8/iq8_chain.h"
    hot = chain.read_bytes()
    retained.apply(source, tree, dual.MODE)
    with pytest.raises(FileExistsError):
        retained.apply(source, tree, dual.MODE)
    assert chain.read_bytes() == hot
    assert (main / "iq_retained.h").read_bytes() == (
        dual.MODE / "iq_retained.h"
    ).read_bytes()
    assert retained._CMAKE in (main / "CMakeLists.txt").read_text(encoding="utf-8")
    code = rx.read_text(encoding="utf-8")
    assert retained._INCLUDE in code
    body = probe.read_text(encoding="utf-8")
    start = body.index("    uint32_t snapshot_crc = ")
    end = body.index("bench_cleanup:", start)
    assert body[:start] == original[:start]
    assert body[end:] == original[original.index("bench_cleanup:", start) :]
    old_line = next(s for s in original.splitlines() if '"IQ8CHAIN %u step' in s)
    assert old_line in body[start:end]
    assert body.count("iq_retained_take(") == 1
    assert "esp_now" not in body[start:end]
    # Compile the real output loop, transfer, and the complete UART dispatcher
    # after line framing. No SDK symbols or real Wi-Fi/serial calls are linked.
    start = body.index("    bool sent = send_bytes(line, strlen(line));", start)
    (tmp_path / "write.inc").write_text(body[start:end], encoding="utf-8")
    begin = code.index("        bool held = iq_retained_busy(")
    stop = code.index("        handle_command(line);", begin) + len(
        "        handle_command(line);"
    )
    (tmp_path / "dispatch.inc").write_text(code[begin:stop], encoding="utf-8")
    _run(
        tmp_path,
        r"""
#include <assert.h>
#include "iq_retained.h"
#define BOOT "0123456789abcdef"
#define KEY BOOT " 99"
#define UART_NUM_0 0
#define pdMS_TO_TICKS(ms) (ms)
#define ESP_OK 0
#define ESP_ERROR_CHECK(err) assert((err)==0)
typedef int esp_err_t;
typedef struct {unsigned step; void *jobs;} iq8_chain_result_t;
static struct {bool listening; char boot[17]; uint32_t round_id;} bench={true,BOOT,99};
static iq_retained_t iq8_hold;
static unsigned writes,offset,fail,trace_reads,triggers,reboots;
static int drain_error;
static const uint8_t *original;
static char last[128];
static uint32_t iq8_hold_crc(const uint8_t *p,uint32_t n) {
    assert(p==original && n==IQ_RETAINED_BYTES);
    return 0x1234u;
}
static uint32_t iq8_hold_update(uint32_t seed,const uint8_t *p,uint32_t bytes){
    assert(p && bytes);
    return seed;
}
static int uart_wait_tx_done(int port,int ms){
    assert(!port && ms==1000);
    return drain_error;
}
static void iq8_trace_keep(uint16_t *p,size_t n){
    assert((void*)p==original && n>IQ_RETAINED_BYTES);
    ++trace_reads;
}
static bool send_bytes(const void *data,size_t bytes) {
    if(++writes==fail) return false;
    if(iq_retained_busy(&iq8_hold)){
        if(writes==1)assert(bytes==36 && !memcmp(data,"IQB1",4));
        else assert(writes==2 && data==original+87*4096 && bytes==2560);
        return true;
    }
    if(writes==1)assert(bytes==9 && !memcmp(data,"IQ8CHAIN\n",9));
    else {
        assert(data==original+offset && bytes && bytes<=32768);
        offset+=(unsigned)bytes;
    }
    return true;
}
static void output(bool valid,bool anchor,unsigned failure,int flush) {
    const unsigned w=16384,count=179456,jobs_count=16;
    size_t total=IQ_RETAINED_BYTES+4000u;
    uint16_t *out=malloc(total);
    original=(const uint8_t *)out;
    bool exact_tail=bench.listening=anchor;
    uint32_t snapshot_crc=valid?0x1234u:0;
    int a,b;
    void *jobs=&a,*allocated_jobs=&b;
    iq8_chain_result_t result={25,jobs}, *r=&result;
    const char line[]="IQ8CHAIN\n";
    writes=offset=0; fail=failure; drain_error=flush;
#include "write.inc"
    assert((out==NULL)==(valid && anchor));
    if(!failure && valid)assert(offset==IQ_RETAINED_BYTES);
    if(!valid)assert(!offset);
    if(!out)assert(iq8_hold.data==original);
    free(out);
    bench.listening=false;
}
static bool lab_mode_command(const char *s,bool idle,char *buf,size_t n) {
    (void)buf; (void)n;
    if(*s!='M')return false;
    assert(!idle);
    return true;
}
static void lab_mode_sent(void){ ++reboots; }
static void handle_command(const char *s){ (void)s; ++triggers; }
static void reply(const char *s){ assert(strlen(s)<sizeof(last)); strcpy(last,s); }
static void request(const char *line,const char *expected) {
    char response[256]="";
    last[0]=0;
    do {
#define send_bytes(x,n) ((void)(x),(void)(n))
#include "dispatch.inc"
#undef send_bytes
    } while(0);
    assert(!strcmp(last,expected));
}
int main(void) {
    request("IHGET","ERR IHGET\n");
    output(true,false,0,0);
    assert(!iq_retained_busy(&iq8_hold));
    output(false,true,0,0);
    assert(!iq_retained_busy(&iq8_hold) && trace_reads==1);
    for(unsigned j=0;j<3;j++){
        // Header failure, interrupted payload, then failure to drain the UART.
        output(true,true,j==0?1:j==1?4:0,j==2?-1:0);
        request("IHOLD " KEY,"@IHOLD 1 " KEY " PARTIAL 358912 00001234 00001234 0\n");
        request("IHFREE " KEY " 00001234 SAVED","ERR IH UNSAVED\n");
        request("MINFO",""); request("MPREP",""); request("MCOMMIT","");
        request("IARM","ERR IH BUSY\n"); request("IQ8CHAINLONG","ERR IH BUSY\n");
        assert(!triggers && !reboots && iq_retained_busy(&iq8_hold));
        request("IHFREE " KEY " 00001234 DISCARD","@IHFREE 1 " KEY " 00001234 DISCARDED\n");
        assert(!iq_retained_busy(&iq8_hold));
    }
    output(true,true,0,0);
    request("IHOLD " KEY,"@IHOLD 1 " KEY " DRAINED 358912 00001234 00001234 1\n");
    request("IHGET " KEY " 00001234 BAD 0","ERR IHGET\n");
    writes=0;
    request("IHGET " KEY " 00001234 0123456789abcdef0123456789abcdef 87","");
    assert(writes==2 && iq8_hold.uart_done && iq8_hold.data==original);
    request("IHOLD " KEY,"@IHOLD 1 " KEY " DRAINED 358912 00001234 00001234 1\n");
    request("IHFREE " KEY " 00001234 SAVED","@IHFREE 1 " KEY " 00001234 RELEASED\n");
    request("IHGET " KEY " 00001234 0123456789abcdef0123456789abcdef 0","ERR IHGET\n");
    assert(!iq_retained_busy(&iq8_hold) && !reboots && !triggers && trace_reads==1);
}
""",
    )
