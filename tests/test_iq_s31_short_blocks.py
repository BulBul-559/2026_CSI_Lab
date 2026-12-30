"""Dual-length IQB1 with simulated DMA and UART. Never touch a real board."""

import hashlib
import io
import shutil
import subprocess
import zlib

import pytest
import test_iq_s31_core as core_tests
from test_iq_air_window_native import _compile
from test_iq_dual_build import _image, _table
from test_iq_install import Memory

from csi_lab.hardware.iq_blocks import Segment, encode
from tools.acceptance import iq_blocks_overlay as blocks
from tools.acceptance import iq_build_s31_core as core
from tools.acceptance import iq_dual_build as dual
from tools.acceptance import iq_install as install

ordinary_iq = core_tests.ordinary_iq
reports = core_tests.reports

_STUB = r"""
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#define LAB_S31_SHORT_BLOCKS 1
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_8BIT 2
static unsigned now, nonce, largest=16515072, bad;
static FILE *out;
static uint32_t esp_random(void){return ++nonce;}
static int64_t esp_timer_get_time(void){return now;}
static unsigned heap_caps_get_largest_free_block(unsigned caps){return largest;}
static void *heap_caps_malloc(unsigned bytes,unsigned caps){return bytes<=largest?malloc(bytes):NULL;}
static uint32_t esp_rom_crc32_le(uint32_t crc,const uint8_t *p,unsigned len){
    uint32_t table[256];
    for(int i=0;i<256;i++){
        uint32_t x=i;
        for(int j=0;j<8;j++) x=(x>>1)^((x&1)?0xedb88320u:0u);
        table[i]=x;
    }
    crc=~crc;
    for(unsigned i=0;i<len;i++) crc=(crc>>8)^table[(crc^p[i])&255u];
    return ~crc;
}
static void send_bytes(const void *p,unsigned count){
    if(fwrite(p,1,count,out)!=count)exit(2);
}
static const char *capture(uint8_t *p,unsigned bytes,unsigned *nodes,int64_t *elapsed,
                           unsigned *clock_pairs,unsigned *backlog){
    if(bad) return "DMA_SEQUENCE";
    if(bytes!=358912 && bytes!=16515072) exit(3);
    *nodes=bytes==358912 ? 90 : 4096;
    *elapsed=bytes==358912 ? 8973 : 412775;
    *clock_pairs=bytes==358912 ? 179454 : 8255490;
    *backlog=1;
    for(unsigned i=0;i<bytes;i++) p[i]=(uint8_t)i;
    return NULL;
}
#include "s31_blocks.inc"
int main(int argc,char **argv){
    out=fopen(argv[1],"wb");
    if(!out) return 4;
    char line[128],reply[256];
    while(fgets(line,sizeof(line),stdin)){
        line[strcspn(line,"\r\n")]=0;
        if(sscanf(line,"time %u",&now)==1)continue;
        if(sscanf(line,"free %u",&largest)==1)continue;
        if(sscanf(line,"fault %u",&bad)==1)continue;
        if(!qb_command(line,reply,sizeof(reply)))send_bytes("PASS\n",5);
    }
    return fclose(out);
}
"""


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    root = tmp_path_factory.mktemp("s31_blocks_c")
    (root / "esp_random.h").touch()
    (root / blocks.MODULE.name).write_bytes(blocks.short_module())
    shutil.copyfile(blocks.PLAN, root / blocks.PLAN.name)
    exe = _compile(root, _STUB)
    dest = root / "uart.bin"

    def run(lines):
        subprocess.run(
            [exe, dest],
            input=("\n".join(lines) + "\n").encode(),
            timeout=12,
            check=True,
        )
        return io.BytesIO(dest.read_bytes())

    return run


@pytest.mark.parametrize(
    "pairs,ready,tail",
    [
        (179456, blocks.SHORT_MARKER, "90 1 8973 179454"),
        (8257536, "QBINFO", "4096 1 412775 8255490"),
    ],
)
def test_native_frames_and_crc_match_python(native, pairs, ready, tail):
    s = Segment(
        "s", "r", "round", "item", "sample", "device", "boot", 1, pairs * 2, 16384
    )
    data = bytes(range(256)) * (pairs // 128)
    name = s.tag.hex()
    crc = f"{zlib.crc32(data):08x}"
    save = f"QBSAVE {name} {crc}"
    indices = [s.count - 1, s.count - 1, *range(s.count - 1)]
    wire = native(
        [
            ready,
            f"QBCAP 00000001 {name}",
            ready,
            save,
            f"QBGET {name} {s.count:04d}",
            *(f"QBGET {name} {i:04d}" for i in indices),
            save,
            save,
        ]
    )
    assert (
        wire.readline()
        == f"@IQB1 READY 00000001 {pairs} 16384 {s.count} 12000 180000\n".encode()
    )
    assert wire.readline() == f"@IQB1 HELD {name} DATA {pairs} {crc} {tail}\n".encode()
    for _ in range(3):
        assert wire.readline() == b"ERR IQB1\n"
    for n in indices:
        offset = n * s.payload
        payload = data[offset : offset + s.payload]
        if pairs == 179456 and n == 21:
            assert len(payload) == 14848
        assert wire.read(len(payload) + 36) == encode(s, offset, payload)
    assert wire.read() == f"@IQB1 SAVED {name} {crc}\n".encode() * 2


def test_profile_is_fixed_by_current_unexpired_challenge(native):
    tag = "a" * 32
    cmd = f"QBCAP 00000001 {tag}"
    q = blocks.SHORT_MARKER
    for wrong in ("QBINFO 1", "QBINFO 0179456", "QBINFO 8257536", "QBINFO 179456 "):
        wire = native([q, wrong, cmd])
        assert wire.readline().startswith(b"@IQB1 READY ")
        assert wire.read() == b"ERR IQB1\n" * 2
    wire = native([q, "QBINFO", cmd, f"QBCAP 00000002 {tag}"])
    assert b" 179456 " in wire.readline() and b" 8257536 " in wire.readline()
    assert wire.read() == b"ERR IQB1\n" * 2
    wire = native(["free 358912", "QBINFO", q, "time 5000000", cmd])
    assert wire.readline() == b"ERR ALLOC\n"
    assert b" 179456 " in wire.readline()
    assert wire.read() == b"ERR IQB1\n"
    wire = native([q, "fault 1", cmd, "fault 0", cmd, f"QBGET {tag} 0000"])
    assert wire.readline().startswith(b"@IQB1 READY ")
    assert wire.read() == b"ERR DMA_SEQUENCE\nERR IQB1\nERR IQB1\n"
    wire = native([q, cmd, "time 12000000", f"QBGET {tag} 0000", "REC 179456 1"])
    assert wire.readline().startswith(b"@IQB1 READY ")
    assert wire.readline().startswith(b"@IQB1 HELD ")
    assert wire.read() == b"ERR IQB1\nPASS\n"


def _binary():
    data = _image("s31", "iq", blocks=True)[:-32] + b"\0" + blocks.SHORT_MARKER.encode()
    return data + hashlib.sha256(data).digest()


def _report(iq):
    return dict(
        iq,
        image=dual.check_image(
            _binary(), "s31", "iq", blocks_bench=True, short_blocks=True
        ),
        short_blocks=True,
        blocks_sources=blocks.short_fingerprints(),
        short_sources=blocks.SHORT_SOURCES.copy(),
    )


def test_candidate_cannot_masquerade_as_standard_or_legacy_blocks(reports, tmp_path):
    csi, iq = reports
    candidate = _report(iq)
    pair = dual.check_pair(csi, candidate)
    assert pair["short_blocks"] and pair["blocks_bench"] and pair["s31_core_reset"]
    assert pair["iq"]["commands"][-1] == blocks.SHORT_MARKER
    for key, value in (
        ("short_blocks", False),
        ("blocks_sources", {}),
        ("short_sources", {}),
        ("image", candidate["image"] | {"sha256": None}),
        ("image", iq["image"]),
    ):
        with pytest.raises(ValueError):
            dual.check_pair(csi, candidate | {key: value})
    for variant in ({"s31_core_reset": False}, {"target": "c5"}, {"core_sources": {}}):
        with pytest.raises(ValueError):
            dual.check_pair(csi | variant, candidate)
    opts = {
        "s31_reset_bench": False,
        "clear_model": False,
        "iq_only": False,
        "short_blocks": True,
    }
    install.check_reset_scope({"firmware_id": 2}, pair, **opts)
    for bad in (
        "iq_only",
        "clear_model",
        "s31_core_reset",
        "s31_reset_bench",
        "short_blocks",
    ):
        with pytest.raises(ValueError):
            install.check_reset_scope(
                {"firmware_id": 2}, pair, **(opts | {bad: bad != "short_blocks"})
            )
    for legacy in (True, False):
        with pytest.raises(ValueError):
            dual.check_image(_binary(), "s31", "iq", blocks_bench=legacy)
    with pytest.raises(ValueError):
        dual.check_image(
            _image("s31", "iq", blocks=True),
            "s31",
            "iq",
            blocks_bench=True,
            short_blocks=True,
        )
    with pytest.raises(ValueError):
        dual.stage(tmp_path / "bad", "s31", "csi", short_blocks=True)
    with pytest.raises(ValueError):
        dual.stage(tmp_path / "bad", "s31", "iq", short_blocks=True, blocks_bench=True)


def test_stage_does_not_change_legacy_overlay(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Local source snapshot needed")
    original, _ = dual.stage(tmp_path / "legacy", "s31", "iq", blocks_bench=True)
    directory, flags = dual.stage(tmp_path / "short", "s31", "iq", short_blocks=True)
    assert (
        original / "main" / blocks.MODULE.name
    ).read_bytes() == blocks.MODULE.read_bytes()
    assert not (original / "main" / blocks.PLAN.name).exists()
    assert blocks.SHORT_FLAG in flags and blocks.is_short_build(tmp_path / "short")
    main = directory / "main"
    elf = b"fixture"
    assert (
        blocks.verify_short(main, elf, install.digest(elf))
        == blocks.short_fingerprints()
    )
    (main / "snapshot.c").write_text("changed")
    with pytest.raises(ValueError):
        blocks.verify_short(main, elf, install.digest(elf))


@pytest.mark.parametrize(
    "fault", [None, "loader", "table", "csi", "iq", "implicit", "corrupt"]
)
def test_only_inactive_iq_is_replaced(monkeypatch, ordinary_iq, fault):
    tool = Memory()
    csi = core_tests.csi_image()
    monkeypatch.setattr(core, "IQ_BYTES", len(ordinary_iq))
    monkeypatch.setattr(
        install, "S31_LOADERS", {install.digest(tool.data[0x2000 : 0x2000 + 14560])}
    )
    tool.data[0x8000:0x9000] = _table().ljust(4096, b"\xff")
    tool.data[0x10000 : 0x10000 + len(csi)] = csi
    tool.data[0x210000 : 0x210000 + len(ordinary_iq)] = ordinary_iq
    tool.data[0x410000:0x418000] = b"Z" * 0x8000
    chunks = [
        (0x210000, _binary()),
        (0x410000, b"unused"),
        (0x10000, csi),
        (0x2000, b"unused"),
        (0x8000, _table()),
    ]
    offset = {"loader": 0x2000, "table": 0x8000, "csi": 0x10040, "iq": 0x2100BE}.get(
        fault
    )
    if offset:
        tool.data[offset] ^= 1
    tool.corrupt = fault == "corrupt"

    def run():
        install.program(
            tool, None, "s31", chunks, False, short_blocks=fault != "implicit"
        )

    if fault:
        with pytest.raises(RuntimeError if tool.corrupt else ValueError):
            run()
    else:
        run()
    assert tool.writes == (
        [(0x210000, len(_binary()))] if fault in (None, "corrupt") else []
    )
    assert tool.data[0x410000:0x418000] == b"Z" * 0x8000
