// C5 only. Injected into the private, opt-in IQ snapshot build. This is a
// wired, single-use experiment. No peer registration, response or TX API.
#pragma once
#if !defined(LAB_IQ_SYNC_BENCH) || !CONFIG_IDF_TARGET_ESP32C5 || !CONFIG_FREERTOS_UNICORE
#error "This bench relies on C5 single-core callback ordering"
#endif
#include "esp_now.h"
#include "iq_tx_wire.h"

typedef struct {
    char boot[17];
    uint8_t source[6], tag[32];
    uint32_t round_id, delay_us, timeout_ms;
    uint32_t rx_us;
    int64_t callback_us, proxy_us, expires;
    TaskHandle_t task;
    bool consumed, listening;
    uint32_t armed;
} iq_bench_t;
static iq_bench_t bench;

static void bench_wipe(void *data, size_t n) {
    volatile uint8_t *p = data;
    while (n--) *p++ = 0;
}

static bool bench_hex(const char *s, uint8_t *out, size_t n) {
    static const char digits[] = "0123456789abcdef";
    if (!s || strlen(s) != 2 * n) return false;
    uint8_t any = 0;
    for (size_t i = 0; i < n; ++i) {
        const char *a = strchr(digits, s[2*i]), *b = strchr(digits, s[2*i+1]);
        if (!a || !b) return false;
        out[i] = (uint8_t)(((a - digits) << 4) | (b - digits));
        any |= out[i];
    }
    return any != 0;
}

static bool bench_number(const char *s, uint32_t lo, uint32_t hi, uint32_t *out) {
    if (!s || !*s || *s == '0') return false;
    uint64_t n = 0;
    for (; *s; ++s) {
        if (*s < '0' || *s > '9') return false;
        n = n * 10 + (*s - '0');
        if (n > hi) return false;
    }
    if (n < lo) return false;
    *out = (uint32_t)n;
    return true;
}

static bool bench_parse(char *line) {
    // Resolve identity through the same wired API as the host. Never alter
    // the shared mode journal or authorize a pending trial image here.
    char info[256], *ctx = NULL;
    if (lab_mode_reserved() || !lab_mode_command("MINFO", true, info, sizeof(info)))
        return false;
    char *fields[9];
    for (unsigned j = 0; j < 9; ++j) {
        fields[j] = strtok_r(j ? NULL : info, " ", &ctx);
        if (!fields[j]) return false;
    }
    if (strcmp(fields[0], "@MODE") || strcmp(fields[1], "1") ||
        strlen(fields[3]) != 16 || strcmp(fields[4], "iq") ||
        strcmp(fields[7], "valid") || strcmp(fields[8], "1")) return false;
    if (!*line || *line == ' ' || strstr(line, "  ") || line[strlen(line) - 1] == ' ') return false;
    char *v[7];
    for (unsigned i = 0; i < 7; ++i) {
        v[i] = strtok_r(i ? NULL : line, " ", &ctx);
        if (!v[i]) return false;
    }
    if (strtok_r(NULL, " ", &ctx) || strcmp(v[0], "IARM") ||
        strcmp(v[1], fields[3]) || !strcmp(v[2], fields[2]) ||
        !bench_hex(v[2], bench.source, 6) || (bench.source[0] & 1u) ||
        !bench_number(v[3], 1, INT32_MAX, &bench.round_id) ||
        !bench_hex(v[4], bench.tag, 32) ||
        !bench_number(v[5], 5000, 500000, &bench.delay_us) ||
        !bench_number(v[6], 1000, 30000, &bench.timeout_ms)) return false;
    memcpy(bench.boot, fields[3], 17);
    return true;
}

static void bench_recv(const esp_now_recv_info_t *info, const uint8_t *data, int n) {
    static const uint8_t all[6] = {255,255,255,255,255,255};
    int64_t now = esp_timer_get_time();
    if (!__atomic_load_n(&bench.armed, __ATOMIC_ACQUIRE) ||
        now >= bench.expires || !info || !info->src_addr || !info->des_addr ||
        !info->rx_ctrl || info->rx_ctrl->channel != 11 ||
        memcmp(info->src_addr, bench.source, 6) || memcmp(info->des_addr, all, 6) ||
        !iq_tx_anchor(data, n, bench.source, bench.round_id, bench.tag)) return;
    // Wi-Fi task only latches evidence and wakes the wired command task.
    bench.rx_us = info->rx_ctrl->timestamp;
    bench.callback_us = now;
    __atomic_store_n(&bench.armed, 0, __ATOMIC_RELEASE);
    xTaskNotifyGive(bench.task);
}

static bool bench_cancelled(void) {
    size_t bytes = 0;
    return uart_get_buffered_data_len(UART_NUM_0, &bytes) != ESP_OK || bytes != 0;
}

static bool bench_error(const char *line) {
    reply(line);
    return false;
}

static bool bench_take(void) {
    // Both DMA descriptors and all snapshot storage have been allocated.
    // IDF 6.1 fills only one byte of the enum. Keep empty writes invalid.
    uint8_t channel=0;
    wifi_second_chan_t second=(wifi_second_chan_t)0xff;
    if (esp_wifi_get_channel(&channel, &second) != ESP_OK || channel != 11 ||
        second != WIFI_SECOND_CHAN_NONE || esp_now_init() != ESP_OK)
        return bench_error("ERR IARM RADIO\n");
    bench.task = xTaskGetCurrentTaskHandle();
    if (esp_now_register_recv_cb(bench_recv) != ESP_OK) {
        esp_now_deinit();
        return bench_error("ERR IARM RADIO\n");
    }
    char line[64];
    snprintf(line, sizeof(line), "IARMED %s %" PRIu32 "\n", bench.boot, bench.round_id);
    ulTaskNotifyTake(pdTRUE, 0);
    bool ready = send_bytes(line, strlen(line)) &&
                 uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(100)) == ESP_OK;
    if (ready) {
        bench.expires = esp_timer_get_time() + 1000LL * bench.timeout_ms;
        __atomic_store_n(&bench.armed, 1, __ATOMIC_RELEASE);
        while (esp_timer_get_time() < bench.expires && !bench_cancelled()) {
            if (ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(2)) && bench.callback_us) break;
        }
    }
    __atomic_store_n(&bench.armed, 0, __ATOMIC_RELEASE);
    esp_err_t unreg = esp_now_unregister_recv_cb();
    esp_err_t stop = esp_now_deinit();
    bench_wipe(bench.tag, sizeof(bench.tag));
    if (unreg != ESP_OK || stop != ESP_OK || !ready)
        return bench_error("ERR IARM RADIO\n");
    if (bench_cancelled()) return bench_error("ERR IARM CANCELLED\n");
    if (!bench.callback_us) return bench_error("ERR IARM TIMEOUT\n");
    // Retire the MAC before the PHY takes ownership. Do not stop the PHY.
    if (esp_wifi_set_mode(WIFI_MODE_NULL) != ESP_OK ||
        esp_wifi_set_promiscuous(true) != ESP_OK ||
        esp_wifi_set_channel(11, WIFI_SECOND_CHAN_NONE) != ESP_OK)
        return bench_error("ERR IARM HANDOFF\n");
    frequency_mhz = 2462;
    rx_ready = false;
    return true;
}

static bool bench_wait(void) {
    const int64_t deadline = bench.callback_us + bench.delay_us;
    while (deadline - esp_timer_get_time() > 4000) {
        if (bench_cancelled()) return false;
        vTaskDelay(1);
    }
    return !bench_cancelled() && esp_timer_get_time() < deadline;
}

static bool bench_gate(void) {
    // The callback and proxy use esp_timer. rx_ctrl is kept separately and
    // never subtracted from a different clock. No UART while SRAM is owned.
    const int64_t deadline = bench.callback_us + bench.delay_us;
    do { bench.proxy_us = esp_timer_get_time(); } while (bench.proxy_us < deadline);
    return bench.proxy_us - deadline <= 100;
}

static void bench_result(void) {
    char line[112];
    snprintf(line, sizeof(line), "@ANCHOR %" PRIu32 " %" PRIu32 " %" PRId64
             " %" PRId64 " CSI_REQUIRED\n", bench.round_id, bench.rx_us,
             bench.callback_us, bench.proxy_us);
    reply(line);
}
