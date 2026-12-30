"""Offline C5 IFIRST tests. No firmware build, serial port or real samples."""

import shutil
import subprocess

import pytest

from tools.acceptance import iq_build_trace as trace
from tools.acceptance import iq_dual_build as dual


def test_first_marker_requires_trace_and_matching_firmware():
    old_code = "iq8_trace_reply(line);"
    old_header = trace.TRACE.encode()
    old_image = b"@ITRACE 1 \0ERR ITRACE EMPTY\n"
    code = old_code + "iq8_first_reply(line);"
    header = old_header + trace.FIRST.encode()
    image = old_image + b"@IFIRST 1 \0ERR IFIRST EMPTY\n"
    assert trace.verify(old_code, old_header, old_image)
    assert trace.verify(code, header, image)
    for bad in (
        (old_code, header, image),
        (code, old_header, image),
        (code, header, old_image),
        (code, header, old_image + b"@IFIRST 1 "),
        ("iq8_first_reply(line);", trace.FIRST.encode(), image[len(old_image) :]),
    ):
        with pytest.raises(ValueError, match="First match"):
            trace.verify(*bad)


def _stage(base, variant):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires locally sealed source bundle")
    app, _ = dual.stage(
        base, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan=variant
    )
    return app, base / "src"


def test_isolated_priority2_changes_only_reconstruction_and_dispatch(tmp_path):
    old, base = _stage(tmp_path / "priority", "priority")
    new, tree = _stage(tmp_path / "first", "first")
    receiver = "main/families/c5_c6_c61/receiver.c"
    code = (new / receiver).read_text(encoding="utf-8")
    handler = (
        '    if (!strncmp(line, "IFIRST", 6)) { iq8_first_reply(line); return; }\n'
    )
    assert code.index(handler) < code.index(
        'if (bench.consumed && strcmp(line, "INFO"))'
    )
    assert code.replace(handler, "") == (old / receiver).read_text(encoding="utf-8")

    for name in ("iq8_chain.h", "iq8_reverse.h", "iq8_pingpong.S"):
        assert (base / "espsoup_iq8" / name).read_bytes() == (
            tree / "espsoup_iq8" / name
        ).read_bytes()
    probe = "espsoup_iq8/iq8_probe.h"
    body = (tree / probe).read_text(encoding="utf-8")
    assert body.index("if (bench.listening) bench_result();") < body.index(trace._RESET)
    assert body.count("iq8_first_note(i, ") == 3
    restored = body.replace(trace.FIRST, "").replace(trace._RESET, "")
    restored = "".join(
        line
        for line in restored.splitlines(keepends=True)
        if "before_match" not in line
    )
    assert restored == (base / probe).read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="priority2"):
        trace.apply_first(new, tree)
    with pytest.raises(ValueError, match="priority2"):
        trace.apply_first(*_stage(tmp_path / "trace", "trace"))


def test_first_poststop_reassembly_and_gating(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("Requires host C compiler")
    _, tree = _stage(tmp_path / "first", "first")
    body = (tree / "espsoup_iq8/iq8_probe.h").read_text(encoding="utf-8")
    start = body.index(
        "    if (valid) {\n        for (unsigned i = w; i < edges[1];",
        body.index(trace._RESET),
    )
    end = body.index("    char line[448];", start)
    pack = body.index("static inline uint16_t iq8_pack_word(")
    (tmp_path / "reassemble.inc").write_text(
        trace._RESET + body[start:end], encoding="utf-8"
    )
    (tmp_path / "first.h").write_text(
        body[pack : body.index("\n}", pack) + 2] + trace.TRACE + trace.FIRST,
        encoding="utf-8",
    )
    source = tmp_path / "first.c"
    source.write_text(
        r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define HALF_WORDS 16384u
#define IQ8_CHAIN_HIGH_BEGIN HALF_WORDS
#define SENTINEL 0xa5a0055au
typedef struct {
    unsigned target,length,edge,ready,missing,bytes,used;
    uint16_t *samples;
} iq8_chain_job_t;
typedef struct {
    iq8_chain_job_t *jobs;
    unsigned step,jobs_count,tail_experiments,missing;
    bool fast_tail;
    uint16_t first_tail[64];
} iq8_chain_result_t;
static iq8_chain_result_t iq8_chain_result;
static struct {bool listening,consumed; uint32_t round_id;} bench;
static unsigned iq8_chain_tail_guard(unsigned opts) {assert(opts==1797); return 32;}
static unsigned replies;
static char last[192];
static void reply(const char *s){ assert(strlen(s)<sizeof(last)); strcpy(last,s); ++replies; }
#include "first.h"

static iq8_chain_job_t jobs[16];
static uint32_t DUMP_WORDS[HALF_WORDS*2],IQ8_ALT_LO[HALF_WORDS];
static uint16_t out[HALF_WORDS*4],samples[7584];
static bool replay(unsigned window, bool match, bool early_failure) {
    // Two consecutive selected samples exercise each post-stop branch in isolation.
    const unsigned first = 3*HALF_WORDS+10375;
    const unsigned w=first, prefix=0, low_end=0, windows_count=4, jobs_count=16, tail_guard=32;
    const unsigned third_high=0,third_low=0,fourth_high=0,fourth_low=0;
    const unsigned fifth_high=0,fifth_low=0,sixth_start=0,sixth_words=0;
    const bool sixth=false,seventh=false,eighth=false,ninth=false;
    const uint16_t *bank1_overlap=NULL,*bank2_overlap=NULL,*bank1_prefix=NULL;
    const uint16_t *bank1_last=NULL,*bank2_last=NULL,*iq8_reverse_tail=NULL;
    iq8_chain_result_t *r=&iq8_chain_result;
    bool valid=!early_failure;
    unsigned edges[5]={0,first,first,first,first};
    for(unsigned i=window+1;i<=4;++i) edges[i]+=2;
    memset(jobs,0,sizeof(jobs));
    *r=(iq8_chain_result_t){.jobs=jobs,.jobs_count=16,.step=early_failure?17:25,
                            .tail_experiments=1797,.fast_tail=true};
    for(unsigned i=0;i<16;i++)jobs[i].missing=32;
    jobs[0]=(iq8_chain_job_t){.target=125056,.length=7552,.samples=samples,
                              .missing=7584-(window==3 && !match?2:0)};
    for(unsigned i=0;i<2;i++) {
        DUMP_WORDS[10375+i]=DUMP_WORDS[HALF_WORDS+10375+i]=match?SENTINEL:0;
        // A normal raw sample whose packed form equals that of the sentinel.
        samples[7+i]=match?iq8_pack_word(86u<<2):0;
    }
    bench.listening=bench.consumed=true;
    bench.round_id=123;
    iq8_trace_mask=0;
    unsigned before=replies;
#include "reassemble.inc"
    if(!valid)iq8_trace_keep(out,sizeof(out));
    assert(before==replies);
    jobs[0].samples=NULL;
    bench.listening=false;
    return valid;
}
static void query(const char *cmd,const char *expected) {
    unsigned before=replies;
    iq8_first_reply(cmd);
    assert(replies==before+1 && strcmp(last,expected)==0);
}
int main(void) {
    query("IFIRST","ERR IFIRST EMPTY\n");
    query("IFIRST 0","ERR IFIRST ARG\n");
    query("IFIRSTX","ERR IFIRST ARG\n");
    assert(iq8_pack_word(SENTINEL)==iq8_pack_word(86u<<2));
    assert(!replay(1,true,false) && iq8_chain_result.missing==2);
    query("IFIRST","@IFIRST 1 123 RAW 59527 1 10375 -1 -1 -1 -1 -1\n");
    assert(!replay(2,true,false) && iq8_chain_result.missing==2);
    query("IFIRST","@IFIRST 1 123 RAW 59527 2 10375 -1 -1 -1 -1 -1\n");
    assert(!replay(3,true,false) && iq8_chain_result.missing==2);
    iq8_trace_reply("ITRACE 0");
    assert(strstr(last,"@ITRACE 1 25 0 DONE ")==last);
    for(unsigned i=0;i<2;i++)
        query("IFIRST","@IFIRST 1 123 PACKED 59527 3 10375 0 7 2 7584 7584\n");
    bench.listening=true;
    query("IFIRST","ERR IFIRST EMPTY\n");
    bench.listening=bench.consumed=false;
    query("IFIRST","ERR IFIRST EMPTY\n");
    assert(!replay(3,true,true) && iq8_chain_result.missing==0);
    query("IFIRST","@IFIRST 1 123 NONE -1 -1 -1 -1 -1 -1 -1 -1\n");
    assert(replay(3,false,false) && iq8_chain_result.missing==0);
    query("IFIRST","ERR IFIRST EMPTY\n");
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "first.exe"
    subprocess.run(
        [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", source, "-o", binary],
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)
