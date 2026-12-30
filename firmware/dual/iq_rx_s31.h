// S31, dual-core, single-use reference reception. Included only by the
// explicit bench overlay, never by the regular snapshot or stream images.
#pragma once
#if !defined(LAB_S31_RX_BENCH) || !CONFIG_IDF_TARGET_ESP32S31 || CONFIG_FREERTOS_UNICORE
#error "S31 reference RX requires its own dual-core bench image"
#endif
#include "esp_now.h"
#include "iq_tx_wire.h"

static const char s31_profile[] __attribute__((used, retain)) =
    "CSI-LAB/S31/IARM/2462/179456";
static portMUX_TYPE anchor_mux = portMUX_INITIALIZER_UNLOCKED;
static struct {
    char boot[17];
    uint8_t source[6], tag[32];
    uint32_t round_id, delay_us, timeout_ms, rx_us;
    int64_t expires, callback_us, proxy_us;
    bool armed, consumed, direct, listening, started;
} bench;

// The build takes the C5 command parser, tag wipe and UART cancellation
// unchanged from iq_rx_bench.h. Neither its callback nor its trigger runs here.
#include "s31_rx_parse.inc"

static void anchor_receive(const esp_now_recv_info_t *info, const uint8_t *data, int n) {
    static const uint8_t all[6] = {255,255,255,255,255,255};
    const int64_t now = esp_timer_get_time();
    if (!info || !info->src_addr || !info->des_addr || !info->rx_ctrl ||
        info->rx_ctrl->channel != 11 || memcmp(info->des_addr, all, 6)) return;
    // Wi-Fi and capture run on different cores. Keep the callback, timeout
    // path and tag destruction ordered. Never notify the PARLIO consumer.
    taskENTER_CRITICAL(&anchor_mux);
    if (bench.armed && now + bench.delay_us < bench.expires &&
        !memcmp(info->src_addr, bench.source, 6) &&
        iq_tx_anchor(data, n, bench.source, bench.round_id, bench.tag)) {
        bench.rx_us = info->rx_ctrl->timestamp;
        bench.callback_us = now;
        bench.armed = false;
    }
    taskEXIT_CRITICAL(&anchor_mux);
}

static const char *anchor_listen(void) {
    uint8_t channel = 0;
    wifi_second_chan_t secondary = (wifi_second_chan_t)0xff;
    if (esp_wifi_get_channel(&channel, &secondary) != ESP_OK || channel != 11 ||
        secondary != WIFI_SECOND_CHAN_NONE || esp_now_init() != ESP_OK)
        return "ERR IARM RADIO\n";
    if (esp_now_register_recv_cb(anchor_receive) != ESP_OK) {
        esp_now_deinit();
        return "ERR IARM RADIO\n";
    }
    char line[64];
    snprintf(line, sizeof(line), "IARMED %s %" PRIu32 "\n", bench.boot, bench.round_id);
    send_bytes(line, strlen(line));
    bool ready = uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(100)) == ESP_OK;
    if (ready) {
        taskENTER_CRITICAL(&anchor_mux);
        bench.expires = esp_timer_get_time() + 1000LL * bench.timeout_ms;
        bench.armed = true;
        taskEXIT_CRITICAL(&anchor_mux);
        while (!bench_cancelled()) {
            taskENTER_CRITICAL(&anchor_mux);
            bool wait = bench.armed && esp_timer_get_time() < bench.expires;
            taskEXIT_CRITICAL(&anchor_mux);
            if (!wait) break;
            vTaskDelay(1);
        }
    }
    taskENTER_CRITICAL(&anchor_mux);
    bench.armed = false;
    taskEXIT_CRITICAL(&anchor_mux);
    esp_err_t unreg = esp_now_unregister_recv_cb();
    esp_err_t stop = esp_now_deinit();
    if (!ready || unreg != ESP_OK || stop != ESP_OK) return "ERR IARM RADIO\n";
    if (bench_cancelled()) return "ERR IARM CANCELLED\n";
    if (!bench.callback_us || esp_timer_get_time() >= bench.expires)
        return "ERR IARM TIMEOUT\n";
    return NULL;
}

// Keep the PHY powered, retire the MAC, then route the diagnostic bus. A
// direct REC can be repeated but permanently excludes IARM until a reboot.
static bool anchor_handoff(const receiver_config_t *config) {
    if (esp_wifi_set_mode(WIFI_MODE_NULL) != ESP_OK ||
        esp_wifi_set_promiscuous(true) != ESP_OK ||
        esp_wifi_set_channel(11, WIFI_SECOND_CHAN_NONE) != ESP_OK) return false;
    esp_phy_rftest_config(1);
    radio_configure(config);
    diagnostic_start();
    return true;
}

static const char *anchor_prepare(char *line, const receiver_config_t *config,
                                  uint8_t **buffer) {
    size_t length = strlen(line);
    bool ok = !bench.consumed && !bench.direct && bench_parse(line);
    bench_wipe(line, length);
    if (bench.consumed || bench.direct) return "ERR IARM CSI_REQUIRED\n";
    if (!ok) return "ERR IARM ARG\n";
    bench.consumed = true;
    *buffer = heap_caps_malloc(2u * 179456u, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!*buffer) return "ERR IARM ALLOC\n";
    const char *error = anchor_listen();
    if (error) return error;
    if (!anchor_handoff(config)) return "ERR IARM HANDOFF\n";
    bench.listening = true;
    return NULL;
}

static bool anchor_gate(void) {
    const int64_t deadline = bench.callback_us + bench.delay_us;
    while (deadline - esp_timer_get_time() > 2000) {
        if (bench_cancelled()) return false;
        vTaskDelay(1);
    }
    while (esp_timer_get_time() < deadline) { }
    if (bench_cancelled()) return false;
    bench.proxy_us = esp_timer_get_time();
    return bench.proxy_us < bench.expires && bench.proxy_us - deadline <= 100;
}

static void anchor_result(void) {
    char line[112];
    snprintf(line, sizeof(line), "@ANCHOR %" PRIu32 " %" PRIu32 " %" PRId64
             " %" PRId64 " CSI_REQUIRED\n", bench.round_id, bench.rx_us,
             bench.callback_us, bench.proxy_us);
    send_bytes(line, strlen(line));
}
