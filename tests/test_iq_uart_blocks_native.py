"""Cross-check the real S31 bench dispatcher against IQB1 for all 1,008 frames."""

import shutil
import subprocess
import zlib

import pytest

from csi_lab.hardware.iq_blocks import HEADER, BlockAssembler, EndReceipt, Segment
from csi_lab.hardware.iq_uart_blocks import BLOCK, COUNT, SIZE
from tools.acceptance.iq_blocks_overlay import MODULE

CC = shutil.which("gcc")

C_SOURCE = r"""
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stdbool.h>
#include <inttypes.h>
#include <assert.h>
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_8BIT 2
static unsigned launches = 0;
static int64_t now = 100000;
static size_t n;
static unsigned char out[16421];
static void send_bytes(const void *p, unsigned size) {
    assert(n + size < sizeof(out));
    memcpy(out+n, p, size); n += size; out[n] = 0;
}
static uint32_t esp_random(void) {return 0x2345;}
static int64_t esp_timer_get_time(void) {return now;}
static size_t heap_caps_get_largest_free_block(unsigned caps) {return 16515072;}
static void *heap_caps_malloc(size_t len, unsigned caps) {return malloc(len);}
static const char *capture(uint8_t *p, unsigned len, unsigned *nodes, int64_t *elapsed,
                           unsigned *clock, unsigned *peak) {
    launches++;
    for (unsigned i=0;i<len;i++) p[i]=(uint8_t)i;
    *nodes=4096; *elapsed=412775; *clock=8255490; *peak=1;
    return NULL;
}
static uint32_t esp_rom_crc32_le(uint32_t seed, const uint8_t *data, unsigned size) {
    uint32_t v = ~seed;
    while(size--) {
        v ^= *data++;
        for (unsigned i=0;i<8;i++) v = (v >> 1) ^ ((v & 1) ? 0xedb88320u : 0u);
    }
    return ~v;
}
#include "s31_blocks.inc"

static char *dispatch(const char *line) {
    n=0;
    char response[256];
    assert(qb_command(line, response, sizeof(response)));
    return (char*)out;
}
static void begin(const char *name) {
    char line[128];
    assert(!strcmp(dispatch("QBINFO"), "@IQB1 READY 00002345 8257536 16384 1008 12000 180000\n"));
    snprintf(line,sizeof(line),"QBCAP 00002345 %s",name);
    assert(!strncmp(dispatch(line),"@IQB1 HELD ",11) && qb_held());
    assert(!strcmp(dispatch(line),"ERR IQB1\n"));
    assert(!strcmp(dispatch("REC 179456 1"),"ERR IQB1\n"));
}
int main(int argc, char **argv) {
    assert(argc==3);
    FILE *frames=fopen(argv[1],"wb");
    assert(frames);
    begin(argv[2]);
    char read[128], save[128];
    snprintf(save,sizeof(save),"QBSAVE %s %s", qb.name, qb.crc);
    assert(!strcmp(dispatch(save),"ERR IQB1\n") && qb_held());
    for(unsigned i=0;i<QB_COUNT;i++) {
        now += 90000;
        snprintf(read,sizeof(read),"QBGET %s %04u",qb.name,i);
        dispatch(read);
        assert(n==16420 && fwrite(out,1,n,frames)==n);
        if(i==503) dispatch(read);
    }
    fclose(frames);
    assert(!strncmp(dispatch(save),"@IQB1 SAVED ",12));
    assert(!qb_held() && qb.saved && launches==1);
    assert(!strncmp(dispatch(save),"@IQB1 SAVED ",12));
    begin("00000000000000000000000000000002");
    now += 12000001;
    assert(!qb_held() && !qb.saved);
    begin("00000000000000000000000000000003");
    for(unsigned i=0;i<15;i++){
        now += 11000000;
        dispatch("QBGET 00000000000000000000000000000003 0000");
        assert(n==16420);
    }
    now += 11000000;
    dispatch("QBGET 00000000000000000000000000000003 0000");
    assert(qb_held());
    now += 5000000;
    assert(!qb_held() && !qb.saved);
    begin("00000000000000000000000000000004");
    assert(!strncmp(dispatch("QBQUIT 00000000000000000000000000000004"),"@IQB1 ABANDONED ",16));
    assert(!qb_held() && !qb.saved && launches==4);
}
"""


@pytest.mark.skipif(not CC, reason="无可选本机 C 编译器")
def test_full_wire_and_board_lease(tmp_path):
    path, exe, frames = (
        tmp_path / "test.c",
        tmp_path / "test.exe",
        tmp_path / "frames.bin",
    )
    (tmp_path / "esp_random.h").write_text("#pragma once\n")
    path.write_text(C_SOURCE, encoding="utf-8")
    subprocess.run(
        [
            CC,
            "-I",
            str(tmp_path),
            "-I",
            str(MODULE.parent),
            "-std=c11",
            "-O2",
            str(path),
            "-o",
            str(exe),
        ],
        check=True,
        timeout=45,
    )
    segment = Segment(
        "lab", "s31", "bench", "record", "one", "device", "boot", 2, SIZE, BLOCK
    )
    subprocess.run([str(exe), str(frames), segment.tag.hex()], check=True, timeout=30)
    reader = BlockAssembler(segment)
    with frames.open("rb") as fp:
        for i in range(COUNT):
            assert reader.accept(fp.read(HEADER.size + BLOCK)) == (i + 1) * BLOCK
        assert not fp.read(1)
    raw = bytes(range(256)) * (SIZE // 256)
    assert reader.verified(EndReceipt(segment.tag, SIZE, zlib.crc32(raw))) == raw
