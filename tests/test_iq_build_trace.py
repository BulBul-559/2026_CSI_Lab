"""Exercise optional diagnostic reads without serial, radio, or ESP-IDF."""

import shutil
import struct
import subprocess

import pytest

from tools.acceptance import iq_build_trace as trace
from tools.acceptance import iq_dual_build as dual


def test_trace_flags_and_binary_agree(tmp_path):
    assert (
        dual.report_directory(True, False, tail_plan="trace").name
        == "iq-dual-bench-trace"
    )
    assert not trace.verify("", b"", b"")
    code = "iq8_trace_reply(line);"
    probe = trace.TRACE.encode()
    image = b"@ITRACE 1 \x00ERR ITRACE EMPTY\n"
    assert trace.verify(code, probe, image)
    for bad in (
        ("", probe, image),
        (code, b"", image),
        (code, probe, b""),
        (code, probe, b"@ITRACE 1 "),
    ):
        with pytest.raises(ValueError, match="disagree"):
            trace.verify(*bad)
    for opts in ({}, {"sync_bench": True}, {"iram_drain": True}):
        with pytest.raises(ValueError, match="unsplit"):
            dual.stage(tmp_path, "c5", "iq", tail_plan="trace", **opts)
    with pytest.raises(ValueError, match="C5 IQ"):
        dual.stage(
            tmp_path, "s31", "iq", tail_plan="trace", sync_bench=True, iram_drain=True
        )


def test_trace_only_marks_after_original_receipt_and_uses_static_jobs(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires locally sealed source bundle")
    for name in ("balance", "trace"):
        app, _ = dual.stage(
            tmp_path / name,
            "c5",
            "iq",
            sync_bench=True,
            iram_drain=True,
            tail_plan=name,
        )
        receiver = (app / "main/families/c5_c6_c61/receiver.c").read_text(
            encoding="utf-8"
        )
        assert ('if (!strncmp(line, "ITRACE", 6))' in receiver) == (name == "trace")
    assert receiver.index("iq8_trace_reply(line);") < receiver.index(
        'bench.consumed && strcmp(line, "INFO")'
    )
    original = tmp_path / "balance/src/espsoup_iq8"
    traced = tmp_path / "trace/src/espsoup_iq8"
    for file in ("iq8_chain.h", "iq8_reverse.h", "iq8_pingpong.S"):
        assert (traced / file).read_bytes() == (original / file).read_bytes()
    body = (traced / "iq8_probe.h").read_text(encoding="utf-8")
    baseline = (original / "iq8_probe.h").read_text(encoding="utf-8")
    assert body.index("iq8_run_on_rtc_stack(") < body.index(
        "if (bench.listening) bench_result();"
    )
    assert (
        body.index("bool sent = send_bytes(line, strlen(line));")
        < body.index("iq8_trace_keep(out, total);")
        < body.index("free(allocated_jobs);")
    )
    reverted = (
        body.replace(trace.TRACE, "", 1)
        .replace(trace.KEEP, "", 1)
        .replace(
            "bool sent = send_bytes(line, strlen(line));\n    if (sent && valid)",
            "if (send_bytes(line, strlen(line)) && valid)",
            1,
        )
    )
    assert reverted == baseline
    with pytest.raises(ValueError, match="static balance"):
        (traced / "iq8_probe.h").write_text("", encoding="utf-8")
        trace.apply(app, tmp_path / "trace/src")


def test_priority_contract_keeps_total_and_requires_trace():
    from tools.acceptance.iq_build_bench import BALANCE_TAIL

    tail = dual.PRIORITY_TAIL
    assert tail[:8] == BALANCE_TAIL[:8]
    assert 116416 + 8640 + sum(tail) == 179456
    assert sum((n + 32) * 2 for n in tail[8::2]) == 14592
    assert tail[8:] == (3072, 2368, 2048, 1600, 1408, 960, 640, 256)
    image = dual.PRIORITY_MARKER.encode() + struct.pack("<16I", *tail)
    report = {
        "trace_plan": True,
        "priority_plan": True,
        "anchor_ninth_pairs": 8640,
        "anchor_tail": tail,
    }
    dual.check_priority_plan(report, image)
    assert dual._tail_variant(report) == "priority"
    assert (
        dual.report_directory(True, False, tail_plan="priority").name
        == "iq-dual-bench-priority2"
    )
    old = {**report, "anchor_tail": dual.FIRST_PRIORITY_TAIL}
    old_image = dual.PRIORITY_MARKER.encode() + struct.pack(
        "<16I", *dual.FIRST_PRIORITY_TAIL
    )
    dual.check_priority_plan(old, old_image)
    assert (
        dual.report_directory(True, False, tail_plan=dual._tail_variant(old)).name
        == "iq-dual-bench-priority"
    )
    for record, blob in ((report, old_image), (old, image)):
        with pytest.raises(ValueError, match="IARM"):
            dual.check_priority_plan(record, blob)
    for bad, data in (
        ({}, image),
        (report, b""),
        (report, image[:-1]),
        ({**report, "trace_plan": False}, image),
        ({**report, "anchor_tail": BALANCE_TAIL}, image),
    ):
        with pytest.raises(ValueError, match="IARM"):
            dual.check_priority_plan(bad, data)


def test_priority_preallocates_late_sram_or_stops_before_arming(tmp_path):
    cc = shutil.which("gcc")
    if not cc or not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires host C compiler and locally sealed source bundle")
    app, _ = dual.stage(
        tmp_path, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan="priority"
    )
    code = (app / "main/families/c5_c6_c61/receiver.c").read_text(encoding="utf8")
    assert "8640, 179456, 1797, 7552, anchor_tail);" in code
    assert "8576, 179456, 1797, 7424, NULL);" in code
    probe = (tmp_path / "src/espsoup_iq8/iq8_probe.h").read_text(encoding="utf8")
    assert trace.MARKER in probe
    begin = probe.index("        const bool late_sram")
    end = probe.index(
        "\n    }\n    if (!status && (options & IQ8_CHAIN_PREBUILT_TAIL))", begin
    )
    assert begin < end < probe.index("!bench_take()")
    (tmp_path / "allocation.inc").write_text(probe[begin:end], encoding="utf8")
    (tmp_path / "sizes.inc").write_text(",".join(map(str, dual.PRIORITY_TAIL)))
    src = tmp_path / "alloc.c"
    src.write_text(
        r"""
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <assert.h>
#define ESP_ERR_NO_MEM 1
struct { bool first_stage; } iq8_chain_result;
struct { bool listening; } bench;
static unsigned calls, fail_at;
static uint16_t storage[8];
static uint16_t *heap_caps_aligned_alloc(unsigned align,unsigned n,unsigned caps){
    assert(align==64 && n%64==0 && caps==1);
    ++calls;
    assert(calls<=8);
    return calls==fail_at ? NULL : storage+calls-1;
}
static void simulate(bool anchor,unsigned fail){
    const unsigned sizes[]={
#include "sizes.inc"
    };
    struct { unsigned length; uint16_t *samples; } jobs[16]={0};
    const unsigned jobs_count=16, tail_guard=32, stage_caps=1;
    for(unsigned i=0;i<16;i++)jobs[i].length=sizes[i];
    uint16_t *staged_spills[8]={0};
    unsigned status=0, staged_bytes=0, staged_jobs=0, first_staged=0;
    const unsigned *exact_tail=anchor?sizes:NULL;
    bench.listening=anchor;
    calls=0;
    fail_at=fail;
#include "allocation.inc"
    assert(calls==(anchor?4:8));
    assert(status==(fail?ESP_ERR_NO_MEM:0));
    if (!fail && anchor)assert(first_staged==8 && staged_jobs==4 && staged_bytes==14592);
    if (!anchor)assert(!first_staged && staged_jobs==8);
    for(unsigned i=0;i<16;i++){
        if((i%2) || (anchor && i<8))assert(!jobs[i].samples);
        else assert(jobs[i].samples==staged_spills[i/2]);
    }
}
int main(void) {
    simulate(false,0);
    for(unsigned fail=0;fail<=4;fail++)simulate(true,fail);
}
""",
        encoding="utf8",
    )
    binary = tmp_path / "alloc.exe"
    subprocess.run([cc, "-std=c11", "-Wall", "-Werror", src, "-o", binary], check=True)
    subprocess.run([binary], check=True, timeout=10)


def test_trace_rows_and_no_replies_outside_explicit_read(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Requires host C compiler")
    (tmp_path / "trace.h").write_text(trace.TRACE, encoding="utf-8")
    (tmp_path / "keep.inc").write_text(trace.KEEP, encoding="utf-8")
    source = tmp_path / "read.c"
    source.write_text(
        r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef struct {
    unsigned target,length,edge,ready,missing,bytes,used;
    uint32_t signature;
    uint16_t *samples;
} iq8_chain_job_t;
typedef struct {
    iq8_chain_job_t *jobs;
    unsigned step,jobs_count,tail_experiments;
} iq8_chain_result_t;
static iq8_chain_result_t iq8_chain_result;
static struct {bool listening, consumed;} bench;
static unsigned iq8_chain_tail_guard(unsigned opts) {assert(opts==1797); return 32;}
static unsigned replies;
static char last[192];
static void reply(const char *s) {assert(strlen(s)<sizeof(last)); strcpy(last,s); ++replies;}
#include "trace.h"
static iq8_chain_job_t jobs[16];
static uint16_t out[16], internal;
static void after_receipt(bool sent,bool valid,bool exact_tail,iq8_chain_job_t *allocated_jobs){
    const iq8_chain_result_t *r=&iq8_chain_result;
    unsigned jobs_count=r->jobs_count;
    size_t total=sizeof(out);
    if(sent && valid) {}
#include "keep.inc"
}
static void query(const char *cmd, const char *expected){
    unsigned before=replies;
    iq8_trace_reply(cmd);
    assert(replies==before+1 && strcmp(last,expected)==0);
}
int main(void) {
    query("ITRACE 0","ERR ITRACE EMPTY\n");
    const char *bad[]={"ITRACE","ITRACE ","ITRACE 00","ITRACE 16","ITRACE -1",
                       "ITRACE 2 ","ITRACE 100","ITRACE 1A","ITRACE  0","ITRACE\t1"};
    for(unsigned i=0;i<sizeof(bad)/sizeof(*bad);i++)query(bad[i],"ERR ITRACE ARG\n");
    bench.consumed=bench.listening=true;
    iq8_chain_result=(iq8_chain_result_t){jobs,17,16,1797};
    for(unsigned i=0;i<16;i++)jobs[i].samples=out+i;
    jobs[0]=(iq8_chain_job_t){.target=125056,.length=7552,.edge=125061,.ready=124885,
                             .bytes=15168,.samples=&internal};
    jobs[8]=(iq8_chain_job_t){.target=167104,.length=2880,.ready=167173,
                             .bytes=5824,.samples=out+8};
    jobs[15]=(iq8_chain_job_t){.target=179072,.length=384,.samples=out+15};
    unsigned before=replies;
    after_receipt(true,true,true,NULL);
    after_receipt(false,false,true,NULL);
    after_receipt(true,false,false,NULL);
    after_receipt(true,false,true,jobs);
    assert(!iq8_trace_mask && replies==before);
    after_receipt(true,false,true,NULL);
    assert(iq8_trace_mask==65537u && replies==before);
    query("ITRACE 8","ERR ITRACE EMPTY\n");
    bench.listening=false;
    for(unsigned i=0;i<16;i++)jobs[i].samples=NULL;
    query("ITRACE 0","@ITRACE 1 17 0 DONE 125056 7552 124885 171 125061 15168 15168 1\n");
    query("ITRACE 8","@ITRACE 1 17 8 FAIL 167104 2880 167173 -69 0 5824 5824 0\n");
    query("ITRACE 15","@ITRACE 1 17 15 SKIP 179072 384 0 NA 0 0 832 0\n");
    iq8_chain_result.step=25;
    query("ITRACE 15","@ITRACE 1 25 15 DONE 179072 384 0 NA 0 0 832 0\n");
    iq8_trace_mask=0;
    query("ITRACE 0","ERR ITRACE EMPTY\n");
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "read.exe"
    subprocess.run(
        [cc, "-std=c11", "-Wall", "-Werror", source, "-o", binary], check=True
    )
    subprocess.run([binary], check=True, timeout=10)
