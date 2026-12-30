"""Host GCC, synthetic LM1 packets, disposable keys, no IDF or device access."""

import hmac
import shutil
import struct
import subprocess

import pytest
from test_iq_air_window_native import (
    _CRC,
    _TRANSPORT,
    _compile,
    _signed_cases,
    fixed_window,
)

from csi_lab.hardware.iq_blocks import encode
from tools.acceptance import iq_build_air_window as window
from tools.acceptance import iq_build_mode
from tools.acceptance import iq_build_remote as remote
from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_dual_build import MODE


@pytest.mark.parametrize("app", ["csi", "iq"])
def test_remote_staging(tmp_path, app):
    mode = tmp_path / "dummy/firmware/dual"
    mode.mkdir(parents=True)
    for name in (
        *window.FILES,
        *window.radio.FILES,
        *iq_build_mode.MODULES,
        "iq_remote.h",
        "iq_remote.c",
    ):
        shutil.copyfile(MODE / name, mode / name)
    main = tmp_path / "dummy/main"
    main.mkdir()
    (main / "lab_keys.h").write_text("// fixture only")
    (main / "modes.c").write_text(
        "static const uint8_t macs[][6]={{2}};\nstatic const uint8_t external0[6]={2};\n"
    )
    root = tmp_path / app
    tree = root / "src"
    if app == "iq":
        if not (dual.iq_build.OUT / "sources.zip").is_file():
            pytest.skip("Requires local source bundle")
        source, _ = dual.stage(
            root, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan="retained"
        )
        folder = source / "main"
    else:
        source = tree
        folder = source / "firmware/dual"
        folder.mkdir(parents=True)
        (source / "main").mkdir()
        for name in ("CMakeLists.txt", "modes.c"):
            shutil.copyfile(MODE.parents[1] / "main" / name, source / "main" / name)
        shutil.copyfile(MODE / "lab_mode.c", folder / "lab_mode.c")
        iq_build_mode.apply(source, mode, tmp_path, app)
    window.radio.apply(source, tree, mode, tmp_path, app)
    window.apply(source, tree, mode, tmp_path, app)
    old = window.evidence(folder, mode, app)
    remote.apply(source, tree, mode, tmp_path, app)
    assert window.evidence(folder, mode, app) == old
    assert (folder / "mode_bench.c").read_bytes() == (
        mode / "mode_bench.c"
    ).read_bytes()
    assert "remote_lm.c" in remote.evidence(folder, mode, app)
    lm = (folder / "remote_lm.c").read_text(encoding="utf8")
    assert "IHPART " not in lm and "MCONFIRM " in lm
    config = (source / "main/CMakeLists.txt").read_text(encoding="utf8")
    assert "LAB_IQ_REMOTE=1" in config
    if app == "iq":
        assert "remote_leaf.c" in config
        code = (folder / "families/c5_c6_c61/receiver.c").read_text(encoding="utf8")
        assert all(
            mark not in code
            for mark in ("IARM", "IQ8CHAINLONG", "FREQ 2462", "iq_link_command")
        )
        assert "8640, 179456, 1797, 7552, anchor_tail);" in code
        assert "lab_mode_command(line, !held," in code
        assert "iq_remote_uart(line," in code
        probe = (tree / "espsoup_iq8/iq8_probe.h").read_text(encoding="utf8")
        assert (
            "valid && signature && !status && count == 179456 && r->step == 25 && !r->missing"
            in probe
        )
        assert "iq8_trace_keep(out, total);" in probe
        assert "bench_wait()" not in probe
        assert (
            probe.count("iq_retained_take(") == 1 and "bench.callback_us" not in probe
        )
    else:
        assert "remote_lm.c" in config and "bridge_reservation(line+34,NULL);" in lm
        assert "iqw_emit_pending(emit);" in (source / "main/modes.c").read_text(
            encoding="utf8"
        )
    with pytest.raises(FileExistsError):
        remote.apply(source, tree, mode, tmp_path, app)
    (folder / "remote_lm.c").write_bytes(b"changed")
    with pytest.raises(ValueError):
        remote.evidence(folder, mode, app)


def _vectors():
    key = "1111111111111111 731 " + "a" * 32
    rows = []

    def packet(kind, content):
        src = int(kind != "C")
        body = (
            bytes.fromhex(f"02000000000{src}02000000000{1 - src}")
            + b"LM1"
            + kind.encode()
            + b"\x22" * 12
            + content.ljust(200, b"\0")
        )
        rows.append(
            "{"
            + ",".join(map(str, body + hmac.digest(b"synthetic", body, "sha256")))
            + "}"
        )

    for text in (
        f"WSNAP {key}",
        f"@WSNAP 1 {key} ACCEPTED\n",
        f"WSTAT {key}",
        f"@WSTAT 1 {key} READY 358912 16cee216 16cee216 1\n",
        f"@WSTAT 1 {key} FAILED\n",
        f"WFREE {key} 16cee216 SAVED",
        f"@WFREE 1 {key} 16cee216 RELEASED\n",
        "MINFO",
        "@MODE 1 020000000001 1111111111111111 iq fields valid 0\n",
        "@MODE 1 020000000001 1111111111111111 iq fields valid 1\n",
        "MPREP 0000000000000011 020000000001",
        "@ERR BUSY\n",
        f"WFREE {key} 16cee217 SAVED",
        f"WSNAP {key.replace('731', '0731')}",
        f"WSTAT {key[:-1]}b",
    ):
        packet("A" if text.startswith("@") else "C", text.encode())
    # The shared fixture covers the variable last window. Check every preceding
    # request, payload and end receipt against the independent Python encoder.
    data, seg, prefix = fixed_window()
    for first in range(0, 2240, 16):
        packet("C", f"{prefix} {first} ffff".encode())
        for ix in range(first, first + 16):
            offset = ix * 160
            packet("D", encode(seg, offset, data[offset : offset + 160]))
        packet(
            "E",
            struct.pack(
                "<4s16sIIIII16s",
                b"IWE1",
                seg.tag,
                first,
                65535,
                65535,
                731,
                0x16CEE216,
                seg.boot.encode(),
            ),
        )
    for confirmed in (7, 0):
        packet(
            "E",
            struct.pack(
                "<4s16sIIIII16s",
                b"IWE1",
                seg.tag,
                2240,
                15,
                confirmed,
                731,
                0x16CEE216,
                seg.boot.encode(),
            ),
        )
    return _signed_cases().removesuffix("};\n") + "," + ",\n".join(rows) + "};\n"


_MOCK = r"""
static int captures;
static int expected;
static bool drain_ok;
static char answer[160];
static void emit(const char *s){snprintf(answer,sizeof(answer),"%s",s);}
static bool drained(void){return drain_ok;}
static bool wire(const void *p,size_t n){return n==36||n==4096||n==2560;}
static int esp_now_send(const uint8_t *peer,const uint8_t *data,size_t n){
    assert(!memcmp(peer,macs[0],6)&&n==248);
    int row=expected;
    if(data[3]=='R')row=1;
    assert(row>0&&!memcmp(data,cases[row]+12,n));
    if(data[3]!='R')expected=data[3]=='D'?row+1:0;
    sent++;
    esp_now_send_info_t info={peer};
    if(fault==8&&row==10)return 0;
    if(fault==0&&row==15)now+=70000; // late WFREE, followed by wireless MINFO
    if(fault==9){
        // Three slow D callbacks consume the payload budget. There is still
        // enough time for the authenticated partial E, even if that is slow.
        now+=90000;
        if(row==5)expected=24+140*18;
    }
    if(row==3&&fault>=10&&fault<=12){
        expected=0;
        if(fault==10)now+=119000; // callback arrives on the 120 ms deadline
        if(fault==11)return 0; // accepted but never called back
        if(fault==12)return -1; // synchronous submission failure
    }
    if(fault==14&&row==6)expected=8;
    if(fault==15&&row==7)now+=120000;
    iqw_sent(&info,(fault==1&&row==10)||(fault==14&&row==4));
    return 0;
}
void lab_mode_sent(void){}
void iq_remote_capture(const char *boot,uint32_t round){
    assert(++captures==1&&!radio.ready&&run.consumed&&!run.pending);
    if(fault==2)return;
    uint8_t *data=malloc(IQW_BYTES);
    for(unsigned i=0;i<IQW_BYTES;i++)data[i]=(uint8_t)(13*i+(i>>9));
    assert(iq_retained_take(snapshot,boot,round,data,IQW_BYTES,0x16cee216,true,false));
}
static void request(int row,int reply){
    assert(!expected&&head==tail);
    head=tail=0;
    receive(0,false);iq_remote_poll();
    expected=reply;
    receive(row,false);iq_remote_poll();
    assert(!expected);
}
static void rescue(void){
    const char *saved="IHFREE 1111111111111111 731 16cee216 SAVED";
    assert(iq_remote_uart(saved,wire,drained,emit)&&snapshot->data);
    now=run.expires;
    request(11,13);
    request(2,0);
    request(16,17);
    for(unsigned i=0;i<=88;++i){
        char text[100];
        snprintf(text,sizeof(text),"IHGET 1111111111111111 731 16cee216 0123456789abcdef0123456789abcdef %u",i%88);
        drain_ok=i!=0;
        assert(iq_remote_uart(text,wire,drained,emit));
        assert(snapshot->uart_done==(i==88));
        if(i<88)assert(iq_remote_uart(saved,wire,drained,emit)&&snapshot->data);
    }
    assert(iq_remote_uart("IHFREE 1111111111111111 731 16cee216 DISCARD",wire,drained,emit)&&snapshot->data);
    assert(iq_remote_uart(saved,wire,drained,emit)&&!snapshot->data);
    assert(!strcmp(answer,"@IHFREE 1 1111111111111111 731 16cee216 RELEASED\n"));
}
int main(int argc,char **argv){
    id=1;fault=atoi(argv[1]);
    iq_retained_t h={0};
    iq_remote_init(&h);
    assert(iq_remote_online()&&!run.consumed&&!h.data);
    request(16,18);
    receive(9,false);iq_remote_poll(); // no challenge
    receive(0,false);iq_remote_poll();
    receive(9,true);iq_remote_poll(); // invalid MAC
    request(22,0); // leading zero
    reserved=true;request(9,0);reserved=false;
    assert(!run.consumed&&!captures);
    request(9,10);
    assert(run.consumed&&!run.pending);
    if(fault==5||fault==8){
        assert(!captures&&!h.data);
        return 0;
    }
    request(9,0); // one-shot despite a fresh challenge
    if(fault==1||fault==2){
        request(11,13);
        assert(!h.data&&captures==(fault==2));
        return 0;
    }
    assert(captures==1&&h.data&&iqr_live()&&!h.uart_done);
    request(16,17); // MINFO idle=0
    request(19,20); // MPREP locked
    request(23,0); // wrong run
    request(2,0); // no access until WSTAT
    request(11,12);
    request(14,0); // WFREE before transfer
    if(fault==3){rescue();return 0;}
    if(fault==4){h.data[0]^=1;request(11,13);request(2,0);request(14,0);assert(h.data);free(h.data);return 0;}
    if(fault==13){
        run.expires=now+200000;
        request(2,25+140*18); // room only for E with a zero bitmap
        assert(!iqw_stalled&&!run.delivered[140]);
        request(16,17);free(h.data);return 0;
    }
    int64_t start=now;
    request(2,3);
    if(fault==9||fault==14){
        assert(!iqw_stalled&&run.delivered[140]==(fault==9?7:13));
        assert(now-start<500000); // includes receiving C and the slow R
        request(16,17);free(h.data);return 0;
    }
    if(fault>=10){
        assert(iqw_stalled&&!iqw_waiting&&run.delivered[140]==(fault==15?15:0));
        // A callback racing a slow API return may already be queued. Neither
        // that value nor a still later callback may be used for a new send.
        int before=sent,pending=ack;
        esp_now_send_info_t info={macs[0]};
        iqw_sent(&info,ESP_NOW_SEND_SUCCESS); // late callback cannot reopen link
        assert(ack==pending);
        request(16,0);
        assert(ack==pending&&sent==before&&h.data&&!run.final_check);
        free(h.data);return 0;
    }
    assert(run.bound&&run.delivered[140]==15&&!run.final_check);
    request(11,12);request(14,0); // still missing the first 140 windows
    assert(h.data&&!run.final_check);
    for(unsigned i=0;i<140;++i)request(24+i*18,25+i*18);
    assert(iqr_all(&run));
    request(14,0); // need a final, verified WSTAT
    request(11,12);
    assert(run.final_check);
    request(21,0); // wrong CRC
    if(fault==6){now=run.expires;request(14,0);assert(h.data);free(h.data);return 0;}
    if(fault==7){h.data[0]^=1;request(14,0);assert(h.data);free(h.data);return 0;}
    request(14,15);
    assert(!h.data&&!run.verified);
    request(16,18);request(14,0);request(9,0);
    assert(captures==1);
}
"""


@pytest.mark.parametrize("app", ["iq", "csi"])
def test_remote_transport(tmp_path, app):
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
        "freertos/task.h",
        "psa/crypto.h",
        "sdkconfig.h",
    ):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    (tmp_path / "iq_link_group.h").write_text(
        '#define IQ_LINK_GROUP "0123456789abcdef0123456789abcdef"\n'
    )
    (tmp_path / "cases.h").write_text(_vectors() if app == "iq" else _signed_cases())
    for name, content in remote._expected(MODE, app).items():
        (tmp_path / name).write_bytes(content)
    code = _TRANSPORT.replace("CRC_FN", _CRC).replace('"iw_lm.c"', '"remote_lm.c"')
    if app == "csi":
        code = "#define LAB_CSI_IMAGE 1\n" + code
        faults = range(6)
    else:
        code = code[: code.index("#ifdef LAB_CSI_IMAGE\nstatic int esp_now_send")]
        code = code.replace(
            '#include "iw_leaf.c"',
            r"""
#define WIFI_MODE_NULL 0
#undef esp_wifi_set_promiscuous
#define esp_wifi_set_promiscuous(v) 0
#define vQueueDelete(q) do{head=tail=0;ack=-1;}while(0)
#define vTaskDelay(t) do{now+=(t)*1000;}while(0)
#define pdMS_TO_TICKS(t) (t)
#define LAB_IQ_REMOTE 1
static bool reserved;
#include "remote_leaf.c"
""",
        ).replace(
            "bool lab_mode_reserved(void){return false;}",
            "bool lab_mode_reserved(void){return reserved;}",
        )
        # FreeRTOS queue handles are pointers. Use pointer-sized handles in the mock too.
        code = code.replace(
            "typedef int QueueHandle_t,wifi_second_chan_t;",
            "typedef void *QueueHandle_t; typedef int wifi_second_chan_t;",
        )
        code = (
            code.replace("((n)==1?2:1)", "((void*)((n)==1?2:1))")
            .replace("xQueueSend(int", "xQueueSend(void *")
            .replace("xQueueReceive(int", "xQueueReceive(void *")
            .replace("queue==2", "queue==(void*)2")
        )
        code += _MOCK
        faults = range(16)
    exe = _compile(tmp_path, code)
    image = exe.read_bytes()
    for family in (remote, window):
        for item in family.MARKERS[app]:
            assert item.encode() in image
    for fault in faults:
        subprocess.run([exe, str(fault)], cwd=tmp_path, check=True, timeout=10)
