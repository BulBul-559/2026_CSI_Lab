"""Receive-only dual-slot overlay for verified IQ-100 temporary source trees."""

from pathlib import Path

ROOTS = {"c5": "espsoup_iq/espsoup-firmware-espsoup", "s31": "s31_iq8_snapshot"}
DEPS = "app_update esp_timer nvs_flash esp_hw_support esp_app_format"


def _once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"IQ source anchor missing or ambiguous: {old[:64]}")
    return text.replace(old, new, 1)


def _span(text, begin, end, replacement):
    if text.count(begin) != 1:
        raise ValueError(f"IQ source anchor missing or ambiguous: {begin}")
    pos = text.index(begin)
    return text[:pos] + replacement + text[text.index(end, pos + len(begin)) :]


# Both boards consume complete LF-terminated ASCII commands. Reject the entire
# line on overflow, embedded NUL or control bytes, including a truncated prefix.
_LOOP = r"""    lab_mode_init();
    char line[256];
    bool discard = false;
    size_t position = 0;
    for (;;) {
        uint8_t ch;
        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1) continue;
        if (ch != '\n') {
            if (ch < 32 || ch > 126 || position >= sizeof(line) - 1) discard = true;
            else if (!discard) line[position++] = ch;
            continue;
        }
        line[position] = '\0';
        position = 0;
        if (discard) {
            discard = false;
            send_bytes("ERR ARG\n", 8);
            continue;
        }
        if (!line[0]) continue;
        char response[256];
        if (lab_mode_command(line, true, response, sizeof(response))) {
            send_bytes(response, strlen(response));
            ESP_ERROR_CHECK(uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)));
            lab_mode_sent();
            continue;
        }
"""

# The only active IQ8 chain sends via burst_serial_send. Keep its byte sink
# independent of the upstream two-port parser and native USB interrupt ring.
_UART = r"""#include "burst_serial.h"
#include "driver/uart.h"
#include "esp_check.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

void burst_serial_init(void) {
    const uart_config_t config = {
        .baud_rate = 4000000, .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE, .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE, .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_0, &config));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0, 11, 12, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 1024, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_flush_input(UART_NUM_0));
}
burst_serial_port_t burst_serial_port(void) { return BURST_SERIAL_UART; }
unsigned burst_serial_baud(void) { return 4000000; }
bool burst_serial_send(const void *p, size_t n) {
    return uart_write_bytes(UART_NUM_0, p, n) == (int)n;
}
"""


_C5 = r"""        handle_command(line);
    }
}

static unsigned listen_mhz(const char *line) {
    if (!strcmp(line, "FREQ 5785")) return 5785;
    if (!strcmp(line, "FREQ 2412")) return 2412;
    if (!strcmp(line, "FREQ 2437")) return 2437;
    if (!strcmp(line, "FREQ 2462")) return 2462;
    return 0;
}

static void handle_command(char *line) {
    unsigned mhz = listen_mhz(line);
    if (!strncmp(line, "SYNC ", 5)) {
        const char *nonce = line + 5;
        size_t n = strlen(nonce);
        if (!n || n > 20 || strspn(nonce, "0123456789") != n ||
            (n == 20 && strcmp(nonce, "18446744073709551615") > 0)) {
            reply("ERR nonce\n");
            return;
        }
        char text[48];
        snprintf(text, sizeof(text), "SYNC %s\n", nonce);
        reply(text);
    } else if (!strcmp(line, "INFO")) {
        char text[64];
        snprintf(text, sizeof(text), BURST_ID " 6 burst %u\n", IQ_WORDS);
        reply(text);
    } else if (mhz) {
        c5_khz_offset = 0;
        frequency_mhz = mhz;
        rx_ready = false;
        prepare_rx();
        reply("OK\n");
    } else if (!strcmp(line, "IQ8CHAINLONG 179456 1797 8576 7424")) {
        iq8_dma_profile = 3;
        iq8_chain_capture_plan(IQ8_CHAIN_SEVENTH_FIFTH, IQ8_CHAIN_SEVENTH_SIXTH,
                               IQ8_CHAIN_SEVENTH_MAX, IQ8_CHAIN_NINTH_EIGHTH,
                               8576, 179456, 1797, 7424, NULL);
        iq8_dma_profile = 0;
    } else {
        reply("ERR command\n");
    }
}
"""


def _c5_receiver(text):
    text = _once(
        text, '#include "driver/usb_serial_jtag.h"', '#include "driver/uart.h"'
    )
    text = _once(
        text,
        "static unsigned frequency_mhz=2412;",
        "static unsigned frequency_mhz=5785;",
    )
    text = _span(
        text,
        "    esp_err_t e=nvs_flash_init();",
        "    ESP_ERROR_CHECK(esp_event_loop_create_default());",
        "    ESP_ERROR_CHECK(nvs_flash_init());\n",
    )
    cut = "    (void)usb_serial_jtag_wait_tx_done("
    if text.count(cut) != 1 or not text.rstrip().endswith(
        'else reply("ERR command\\n");\n}'
    ):
        raise ValueError("Unrecognized C5 dispatcher")
    return (
        '#include "lab_mode.h"\n'
        + text[: text.index(cut)]
        + "    burst_serial_init();\n"
        + _LOOP
        + _C5
    )


_S31 = r"""        size_t max_pairs = heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) / 2;
        if (strcmp(line, "INFO") == 0) {
            snprintf(line, sizeof(line), "S31SNAP %u %u %zu\n", FREQUENCY, SAMPLE_RATE, max_pairs);
            send_bytes(line, strlen(line));
            continue;
        }
        unsigned pairs = !strcmp(line, "REC 179456 1") ? 179456u :
                         !strcmp(line, "REC 8257536 1") ? 8257536u : 0;
        if (!pairs || pairs > max_pairs) {
            send_bytes("ERR ARG\n", 8);
            continue;
        }
"""


def _s31(text):
    text = _span(
        text,
        "    size_t max_pairs = heap_caps_get_largest_free_block(",
        "        uint8_t *buffer = heap_caps_malloc(",
        _LOOP + _S31,
    )
    text = _once(
        text,
        "            if (export) {\n                send_bytes(buffer, 2u * pairs);\n            }",
        "            send_bytes(buffer, 2u * pairs);",
    )
    return '#include "lab_mode.h"\n' + text


def apply_iq_overlay(tree: Path, target: str, mode_dir: Path):
    """Modify only the selected extracted application, never the shared files."""
    if target not in ROOTS or not (tree / "manifest.json").is_file():
        raise ValueError("IQ overlay requires a fresh iq_build.restore extraction")
    main = tree / ROOTS[target] / "main"
    shared = {
        main / name: (mode_dir / name).read_bytes()
        for name in ("lab_mode.h", "lab_mode.c")
    }
    if any(p.exists() or p.is_symlink() for p in shared):
        raise FileExistsError("IQ overlay already installed")
    cmake = main / "CMakeLists.txt"
    build = cmake.read_text(encoding="utf-8")
    edits = {}
    if target == "c5":
        receiver = main / "families/c5_c6_c61/receiver.c"
        serial = main / "common/burst_serial.c"
        edits[receiver] = _c5_receiver(receiver.read_text(encoding="utf-8"))
        if "int burst_serial_poll_line(" not in serial.read_text(encoding="utf-8"):
            raise ValueError("Unrecognized C5 transport")
        edits[serial] = _UART
        build = _once(build, 'SRCS "${receiver}" ', 'SRCS lab_mode.c "${receiver}" ')
        build = _once(
            build, 'PRIV_INCLUDE_DIRS "common"', 'PRIV_INCLUDE_DIRS "." "common"'
        )
        build = _once(
            build, "REQUIRES ${dependencies})", "REQUIRES ${dependencies} " + DEPS + ")"
        )
    else:
        receiver = main / "snapshot.c"
        edits[receiver] = _s31(receiver.read_text(encoding="utf-8"))
        build = _once(build, "SRCS snapshot.c", "SRCS lab_mode.c snapshot.c")
        build = _once(
            build, "PRIV_REQUIRES esp_wifi", "PRIV_REQUIRES " + DEPS + " esp_wifi"
        )
    edits[cmake] = build
    if "nvs_flash_erase(" in edits[receiver]:
        raise ValueError("Automatic NVS erase is forbidden")
    for p in [*edits, *shared]:
        if not p.resolve().is_relative_to(tree.resolve()) or p.is_symlink():
            raise ValueError("IQ overlay path outside extraction")
    for path, source in edits.items():
        path.write_text(source, encoding="utf-8", newline="\n")
    for path, data in shared.items():
        path.write_bytes(data)
