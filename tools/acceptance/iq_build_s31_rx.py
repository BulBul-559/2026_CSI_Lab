"""Opt-in S31 CH11 receive overlay for an isolated, dual-slot snapshot tree."""

import shutil

from .iq_overlay import _once, _span

FILES = ("iq_tx_wire.h", "iq_rx_bench.h", "iq_rx_s31.h")
MARKER = "CSI-LAB/S31/IARM/2462/179456"


def parser(source):
    """Share the wired grammar, without importing C5 single-core assumptions."""
    start = source.index("static void bench_wipe(")
    end = source.index("static void bench_recv(", start)
    cancel = source.index("static bool bench_cancelled(", end)
    stop = source.index("static bool bench_error(", cancel)
    result = source[start:end] + source[cancel:stop]
    if result.count("static bool bench_parse(") != 1 or "esp_now_" in result:
        raise ValueError("Unexpected shared IARM parser")
    return result


_DISPATCH = r"""        uint8_t *buffer = NULL;
        unsigned pairs = 179456u;
        if (!strncmp(line, "IARM", 4)) {
            const char *error = anchor_prepare(line, &config, &buffer);
            bench_wipe(bench.tag, sizeof(bench.tag));
            if (error) {
                free(buffer);
                send_bytes(error, strlen(error));
                continue;
            }
        } else {
            if (bench.consumed) {
                const char *error = "ERR IARM CSI_REQUIRED\n";
                send_bytes(error, strlen(error));
                continue;
            }
            pairs = !strcmp(line, "REC 179456 1") ? 179456u :
                    !strcmp(line, "REC 8257536 1") ? 8257536u : 0;
            if (!pairs || pairs > max_pairs || lab_mode_reserved()) {
                send_bytes("ERR ARG\n", 8);
                continue;
            }
            buffer = heap_caps_malloc(2u * pairs, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            if (!buffer) {
                send_bytes("ERR ALLOC\n", 10);
                continue;
            }
            if (!bench.direct && !anchor_handoff(&config)) {
                const char *error = "ERR IARM HANDOFF\n";
                bench.consumed = true;
                free(buffer);
                send_bytes(error, strlen(error));
                continue;
            }
            bench.direct = true;
        }
"""


def snapshot(text):
    text = _once(text, "    radio_configure(&config);\n    diagnostic_start();\n", "")
    text = _once(
        text,
        '#include "radio.inc"',
        '''#include "radio.inc"
static void send_bytes(const void *, unsigned);
#include "iq_rx_s31.h"''',
    )
    text = _span(
        text,
        '        unsigned pairs = !strcmp(line, "REC 179456 1")',
        "        unsigned nodes = 0;",
        _DISPATCH,
    )
    start = "    ESP_ERROR_CHECK(parlio_rx_soft_delimiter_start_stop(unit, delimiter, true));"
    text = _once(
        text,
        start,
        """    if (bench.listening && !anchor_gate()) {
        ESP_ERROR_CHECK(parlio_rx_unit_disable(unit));
        return "IARM MISSED";
    }
"""
        + start
        + "\n    bench.started = bench.listening;",
    )
    # Data collection and all DMA/FIFO checks finish before any UART output.
    return _once(
        text,
        "        if (failure) {",
        """        if (bench.started) anchor_result();
        bench.listening = false;
        bench.started = false;
        if (failure) {""",
    )


def radio(text):
    text = _once(text, "    esp_phy_rftest_config(1);\n", "")
    return _once(
        text,
        """    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE));""",
        "    ESP_ERROR_CHECK(esp_wifi_set_channel(11, WIFI_SECOND_CHAN_NONE));",
    )


def apply(source, mode):
    main = source / "main"
    changes = {
        "snapshot.c": snapshot((main / "snapshot.c").read_text(encoding="utf-8")),
        "radio.inc": radio((main / "radio.inc").read_text(encoding="utf-8")),
        "s31_rx_parse.inc": parser(
            (mode / "iq_rx_bench.h").read_text(encoding="utf-8")
        ),
        "CMakeLists.txt": (main / "CMakeLists.txt").read_text(encoding="utf-8")
        + """
if(NOT LAB_S31_RX_BENCH OR NOT IDF_TARGET STREQUAL "esp32s31")
    message(FATAL_ERROR "S31 reference reception requires explicit opt-in")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_S31_RX_BENCH=1)
""",
    }
    for name in (*changes, *FILES):
        path = main / name
        if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
            raise ValueError("Unexpected S31 overlay path")
        if name in (*FILES, "s31_rx_parse.inc") and path.exists():
            raise FileExistsError("S31 RX bench already staged")
    for name in FILES:
        shutil.copyfile(mode / name, main / name)
    for name, text in changes.items():
        (main / name).write_text(text, encoding="utf-8", newline="\n")
