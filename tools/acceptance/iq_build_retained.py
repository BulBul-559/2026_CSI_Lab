"""Wired C5 post-capture integrity bench, applied only to a fresh staging tree.

Call apply(source, tree, mode_dir) after staging a priority2 or first overlay.
The isolated build must also opt in with -DLAB_IQ_RETAINED_BENCH=ON.
"""

import shutil
from pathlib import Path

from .iq_build_bench import PRIORITY_MARKER, PRIORITY_TAIL
from .iq_build_trace import KEEP, TRACE
from .iq_overlay import ROOTS, _once

FILES = ("iq_retained.h",)
MARKERS = ("@IHOLD 1 ", "@IHCHECK 1 ", "@IHFREE 1 ")
REQUIRED = (*MARKERS, "@IFIRST 1 ", "@ITRACE 1 ", PRIORITY_MARKER)
FLAG = "-DLAB_IQ_RETAINED_BENCH=ON"

_CMAKE = """
if(NOT LAB_IQ_RETAINED_BENCH OR NOT LAB_IQ_SYNC_BENCH OR NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "Retained C5 IQ requires a dedicated wired sync bench")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_RETAINED_BENCH=1)
"""

_INCLUDE = r"""#if !defined(LAB_IQ_RETAINED_BENCH) || !defined(LAB_IQ_SYNC_BENCH) || !CONFIG_IDF_TARGET_ESP32C5
#error "Explicit retained C5 IQ bench required"
#endif
#include "iq_retained.h"
static iq_retained_t iq8_hold;
static uint32_t iq8_hold_crc(const uint8_t *p, uint32_t bytes) {
    return esp_rom_crc32_le(0, p, bytes);
}
static uint32_t iq8_hold_update(uint32_t seed, const uint8_t *p, uint32_t bytes) {
    return esp_rom_crc32_le(seed, p, bytes);
}
"""

_FREEZE = r"""    if (valid && bench.listening && exact_tail && jobs_count == 16) {
        bool drained = wire_ok &&
            uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)) == ESP_OK;
        // Transfer ownership after the original header and payload. Leave all
        // descriptor, DMA and internal staging cleanup on the existing path.
        if (iq_retained_take(&iq8_hold, bench.boot, bench.round_id, out,
                              count * 2u, snapshot_crc, valid, drained))
            out = NULL;
    }
"""


def _capture(body):
    if TRACE not in body or KEEP not in body:
        raise ValueError("Missing C5 priority2 trace")
    begin = body.index(
        "    char line[448];", body.index("static void iq8_chain_capture_plan(")
    )
    end = body.index("bench_cleanup:", begin)
    code = body[begin:end]
    # Reuse the existing IQ8CHAIN CRC, computed before any UART bytes leave.
    digest = "valid ? esp_rom_crc32_le(0, (const uint8_t *)out, count * 2) : 0"
    code = _once(code, digest, "snapshot_crc")
    code = "    uint32_t snapshot_crc = " + digest + ";\n" + code
    code = _once(
        code,
        "    if (sent && valid)",
        "    bool wire_ok = sent;\n    if (sent && valid)",
    )
    code = _once(
        code,
        "if (!send_bytes(out + i, chunk * 2)) break;",
        "if (!send_bytes(out + i, chunk * 2)) { wire_ok = false; break; }",
    )
    return body[:begin] + code + _FREEZE + body[end:]


def _receiver(text):
    table = (
        "static const unsigned anchor_tail[] = {"
        + ", ".join(map(str, PRIORITY_TAIL))
        + "};"
    )
    if (
        PRIORITY_MARKER not in text
        or table not in text
        or "8640, 179456, 1797, 7552, anchor_tail);" not in text
        or "iq8_trace_reply(line);" not in text
        or "bench.consumed = true;" not in text
    ):
        raise ValueError("Retention requires the one-shot priority2 receiver")
    text = _once(text, '#include "iq8_probe.h"', _INCLUDE + '#include "iq8_probe.h"')
    text = _once(
        text,
        "        if (lab_mode_command(line, true, response, sizeof(response))) {",
        """        bool held = iq_retained_busy(&iq8_hold);
        if (lab_mode_command(line, !held, response, sizeof(response))) {""",
    )
    # A UART fault in response to MINFO must not reboot away the sole copy.
    text = _once(
        text,
        "            ESP_ERROR_CHECK(uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)));",
        """            esp_err_t drained = uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000));
            if (held) continue;
            ESP_ERROR_CHECK(drained);""",
    )
    return _once(
        text,
        "        handle_command(line);",
        r"""        if (iq_retained_get(&iq8_hold, line, iq8_hold_update, send_bytes, reply)) continue;
        if (iq_retained_command(&iq8_hold, line, iq8_hold_crc, reply)) continue;
        if (held && strcmp(line, "INFO")) {
            reply("ERR IH BUSY\n");
            continue;
        }
        handle_command(line);""",
    )


def apply(source: Path, tree: Path, mode_dir: Path):
    """Keep a validated IQ segment in the original PSRAM allocation, once."""
    main = source / "main"
    receiver = main / "families/c5_c6_c61/receiver.c"
    probe = tree / "espsoup_iq8/iq8_probe.h"
    cmake = main / "CMakeLists.txt"
    module = main / FILES[0]
    if (
        source != tree / ROOTS["c5"]
        or not (tree / "manifest.json").is_file()
        or not (main / "lab_mode.c").is_file()
        or not (main / "iq_rx_bench.h").is_file()
        or (main / "mode_bench.c").exists()
        or any(
            p.is_symlink() or not p.resolve().is_relative_to(tree.resolve())
            for p in (receiver, probe, cmake, module)
        )
    ):
        raise ValueError("Expected isolated C5 sync source tree")
    if module.exists():
        raise FileExistsError("Retention overlay already installed")
    changes = {
        receiver: _receiver(receiver.read_text(encoding="utf-8")),
        probe: _capture(probe.read_text(encoding="utf-8")),
        cmake: cmake.read_text(encoding="utf-8") + _CMAKE,
    }
    shutil.copyfile(mode_dir / module.name, module)
    for path, text in changes.items():
        path.write_text(text, encoding="utf-8", newline="\n")
