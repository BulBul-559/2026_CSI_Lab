"""Opt-in S31 CSI overlay. Keep the archived IQ slot and mode sources intact."""

from . import iq_build

FLAG = "-DLAB_S31_CORE_RESET=ON"
FILE = "s31_core_reset.h"
MARKER = "CSI-LAB/S31/CORE-RESET/1/QUIET"
IQ_SHA256 = "78a6255dfe4603fe97876493cfac1aaba0ccbcfdf65a1ef3321fdc1ffb2b4800"
IQ_BYTES = 767376
IQ_ELF = "6e84a66c101f6bb8c900bf68cf81e1a6b6a7439317b5cf3e370e172775d75a20"


def _files(root, mode):
    def text(name):
        return (root / "main" / name).read_text(encoding="utf8")

    control = text("control.h")
    modes = text("modes.c")
    announce = "CSI-LAB/SYNC/NO-ANNOUNCE/1"
    old = "emit(answer,strlen(answer));\n                        lab_mode_sent();"
    if (
        control.count("LAB_IQ_SYNC_BENCH") != 3
        or control.count(announce) != 1
        or modes.count(old) != 1
        or modes.count("lab_mode_sent();") != 1
    ):
        raise ValueError("The S31 mode dispatch or heartbeat source changed")
    control = control.replace("LAB_IQ_SYNC_BENCH", "LAB_S31_CORE_RESET").replace(
        announce, MARKER
    )
    modes = '#include "s31_core_reset.h"\n' + modes.replace(
        old, "if(!s31_mode_reply(answer))drops++;"
    )
    cmake = (
        text("CMakeLists.txt")
        + """
if(NOT LAB_S31_CORE_RESET OR NOT LAB_DUAL_MODE OR NOT CSI_MULTI OR LAB_IQ_SYNC_BENCH OR NOT IDF_TARGET STREQUAL "esp32s31")
    message(FATAL_ERROR "S31 CSI core reset requires the dedicated wired bench")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_S31_CORE_RESET=1)
"""
    )
    return {
        "main/CMakeLists.txt": cmake.encode(),
        "main/control.h": control.encode(),
        "main/modes.c": modes.encode(),
        "firmware/dual/" + FILE: (mode / FILE).read_bytes(),
    }


def apply(source, root, mode):
    if source.resolve() == root.resolve() or (source / "firmware/dual" / FILE).exists():
        raise ValueError("S31 core reset requires fresh CSI staging")
    for name, data in _files(root, mode).items():
        (source / name).write_bytes(data)


def evidence(source, root, mode, elf, elf_sha256):
    expected = _files(root, mode)
    if any(
        (source / k).is_symlink() or (source / k).read_bytes() != v
        for k, v in expected.items()
    ):
        raise ValueError("Unexpected S31 reset source or dispatch")
    if (
        iq_build.digest(elf) != elf_sha256
        or b"esp_rom_software_reset_system\0" not in elf
    ):
        raise ValueError("S31 CSI reset ELF mismatch")
    return {k: iq_build.digest(v) for k, v in expected.items()}


def distinct_iq_digest(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and not set(value) - set("0123456789abcdef")
        and value != IQ_SHA256
    )


def check_pair(csi, iq, root, mode, commands, iq_markers, table, *, short_blocks=False):
    """Accept either the archived IQ application or the exact short IQB1 overlay."""
    common = {
        "app",
        "target",
        "image",
        "bootloader",
        "work",
        "hardware_tested",
        "mode_sources",
        "configuration",
        "idf_commit",
        "partition_sha256",
    }
    iq_fields = set()
    if short_blocks:
        from . import iq_blocks_overlay as blocks

        iq_fields = {"blocks_sources", "short_blocks", "short_sources"}
        iq_markers += blocks.MARKERS + (blocks.SHORT_MARKER,)
        if (
            iq.get("short_blocks") is not True
            or iq.get("short_sources") != blocks.SHORT_SOURCES
            or iq.get("blocks_sources") != blocks.short_fingerprints()
            or not distinct_iq_digest(iq["image"].get("sha256"))
        ):
            raise ValueError("S31 core reset requires verified dual-length IQB1")
    if (
        csi.get("s31_core_reset") is not True
        or csi.get("target") != "s31"
        or csi.get("partition_sha256") != table
        or csi.get("idf_commit") != iq_build.IDF
        or set(csi) - common - {"s31_core_reset", "core_sources"}
        or set(iq) - common - iq_fields
        or tuple(csi["image"].get("commands", ())) != commands + ("@LAB ", MARKER)
        or tuple(iq["image"].get("commands", ())) != commands + iq_markers
        or (not short_blocks and iq["image"].get("sha256") != IQ_SHA256)
        or csi.get("mode_sources")
        != {
            n: iq_build.digest((mode / n).read_bytes())
            for n in ("lab_mode.c", "lab_mode.h")
        }
        or csi.get("core_sources")
        != {n: iq_build.digest(data) for n, data in _files(root, mode).items()}
    ):
        raise ValueError("S31 core reset needs quiet CSI and a matching IQ image")
