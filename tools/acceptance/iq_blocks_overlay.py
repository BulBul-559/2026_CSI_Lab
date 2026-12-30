"""Optional S31 2 Mbaud IQB1 bench. Never modify archived sources or normal builds."""

from pathlib import Path

from .iq_build import digest
from .iq_overlay import ROOTS, _once

MODULE = Path(__file__).resolve().parents[2] / "firmware/iq_blocks/s31_blocks.inc"
MARKERS = ("QBINFO", "QBCAP", "QBGET", "QBSAVE", "QBQUIT", "@IQB1 HELD")
SHORT_MARKER = "QBINFO 179456"
PLAN = MODULE.with_name("s31_block_plan.h")
SHORT_FLAG = "-DLAB_S31_SHORT_BLOCKS=ON"
# LF-normalized, reviewed dispatcher, DMA source and build recipe.
SHORT_SOURCES = {
    "snapshot.c": "89aa47229b3fd750e1cd3fdea6cbdc18681c2caea0fffdbf099991f5fa5c345d",
    "CMakeLists.txt": "09de55e18570f6c1184b5e1cb37d6bc6e59188cd4a5a2d33df5005b306c2aeef",
    "radio.inc": "4f0a81926f5313568cd8c3c4c1b344e21bddc490ac2f80d93b3f90ce7ce98591",
}
SHORT_CMAKE = """
if(NOT LAB_S31_SHORT_BLOCKS OR NOT IDF_TARGET STREQUAL "esp32s31")
    message(FATAL_ERROR "Dual length IQB1 requires an explicit S31 build")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_S31_SHORT_BLOCKS=1)
"""


def short_module():
    # Derive only the geometry-specific lines in the isolated candidate.
    # Keep the original long-only module (and its archived digest) intact.
    source = MODULE.read_text(encoding="utf8")
    source = _once(
        source, "static struct {", '#include "s31_block_plan.h"\n\nstatic struct {'
    )
    source = _once(
        source, "index * QB_BLOCK, QB_BLOCK", "index * QB_BLOCK, qb_chunk_length(index)"
    )
    source = _once(
        source,
        "chunk, QB_BLOCK);\n    memcpy(header + 32",
        "chunk, fields[2]);\n    memcpy(header + 32",
    )
    source = _once(
        source, "send_bytes(chunk, QB_BLOCK);", "send_bytes(chunk, fields[2]);"
    )
    source = _once(
        source,
        "    qb.saved = false;",
        "    qb_current = qb_pending;\n    qb.saved = false;",
    )
    source = _once(
        source, "heap_caps_malloc(QB_BYTES,", "heap_caps_malloc(qb_current->bytes,"
    )
    source = _once(
        source, "capture(qb.raw, QB_BYTES,", "capture(qb.raw, qb_current->bytes,"
    )
    source = _once(
        source,
        "esp_rom_crc32_le(0, qb.raw, QB_BYTES)",
        "esp_rom_crc32_le(0, qb.raw, qb_current->bytes)",
    )
    source = _once(
        source, "qb.name, QB_PAIRS, qb.crc", "qb.name, qb_current->pairs, qb.crc"
    )
    source = _once(
        source,
        '    if (!held && !strcmp(line, "QBINFO")) {',
        """    if (!held && !strncmp(line, "QBINFO", 6)) qb.activation = 0;
    const qb_plan_t *plan = qb_info_plan(line);
    if (!held && plan) {""",
    )
    source = _once(
        source, ">= QB_BYTES) {", ">= plan->bytes) {\n            qb_pending = plan;"
    )
    source = _once(
        source,
        "qb.challenge, QB_PAIRS, QB_BLOCK, QB_COUNT",
        "qb.challenge, plan->pairs, QB_BLOCK, plan->count",
    )
    source = _once(
        source,
        "bool armed = qb.activation >",
        "bool armed = qb_pending && qb.activation >",
    )
    source = _once(source, "if (n < QB_COUNT)", "if (n < qb_current->count)")
    source = _once(source, "qb.unique == QB_COUNT", "qb.unique == qb_current->count")
    return source.encode()


def short_fingerprints():
    return {MODULE.name: digest(short_module()), PLAN.name: digest(PLAN.read_bytes())}


def verify_short(main, elf, elf_sha):
    expected = short_fingerprints()
    if (
        digest(elf) != elf_sha
        or any(
            (main / name).is_symlink() or digest((main / name).read_bytes()) != sha
            for name, sha in expected.items()
        )
        or any(
            (main / name).is_symlink()
            or digest((main / name).read_text(encoding="utf8").encode()) != sha
            for name, sha in SHORT_SOURCES.items()
        )
    ):
        raise ValueError("S31 dual-length IQB1 source, geometry or ELF mismatch")
    return expected


def is_short_build(run):
    return (run / "src" / ROOTS["s31"] / "main" / PLAN.name).is_file()


def apply_blocks_overlay(tree: Path, *, short_blocks=False):
    main = tree / ROOTS["s31"] / "main"
    receiver = main / "snapshot.c"
    module = main / MODULE.name
    if (
        not (tree / "manifest.json").is_file()
        or not (main / "lab_mode.c").is_file()
        or not main.resolve().is_relative_to(tree.resolve())
        or receiver.is_symlink()
        or module.is_symlink()
        or (main / "s31_stream.c").exists()
    ):
        raise ValueError("IQB1 requires an isolated S31 dual-slot baseline")
    if module.exists():
        raise FileExistsError("IQB1 overlay already installed")
    source = _once(
        receiver.read_text(encoding="utf-8"),
        "static void command_loop(void *arg) {",
        '#include "s31_blocks.inc"\n\nstatic void command_loop(void *arg) {',
    )
    source = _once(
        source,
        "        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1) continue;",
        """        (void)qb_held();
        if (uart_read_bytes(UART_NUM_0, &ch, 1, pdMS_TO_TICKS(100)) != 1) continue;""",
    )
    source = _once(
        source, "lab_mode_command(line, true,", "lab_mode_command(line, !qb_held(),"
    )
    anchor = "        size_t max_pairs = heap_caps_get_largest_free_block("
    source = _once(
        source,
        anchor,
        "        if (qb_command(line, response, sizeof(response))) continue;\n"
        + anchor,
    )
    if source.index("if (lab_mode_command") > source.index("if (qb_command"):
        raise ValueError("IQB1 requires an active mode reservation check")
    if short_blocks:
        plan = main / PLAN.name
        cmake = main / "CMakeLists.txt"
        if plan.exists() or plan.is_symlink() or cmake.is_symlink():
            raise ValueError("Short IQB1 needs its own isolated build tree")
        module.write_bytes(short_module())
        plan.write_bytes(PLAN.read_bytes())
        with cmake.open("a", encoding="utf8", newline="\n") as handle:
            handle.write(SHORT_CMAKE)
    else:
        module.write_bytes(MODULE.read_bytes())
    receiver.write_text(source, encoding="utf-8", newline="\n")
