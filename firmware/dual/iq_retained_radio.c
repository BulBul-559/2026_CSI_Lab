// Single use C5 B, after the DMA owner has returned and the snapshot is pinned.
// No task is created. The existing command task owns both UART and LM1 dispatch.
#include "sdkconfig.h"
#if !defined(LAB_IQ_RETAINED_RADIO) || !defined(LAB_IQ_RETAINED_BENCH) || \
    !CONFIG_IDF_TARGET_ESP32C5 || !CONFIG_FREERTOS_UNICORE
#error "Dedicated C5 retained-radio candidate only"
#endif
#include "iq_retained_radio.h"
#include "esp_rom_crc.h"

static struct {
    const iq_retained_t *held;
    int peer;
    int64_t expires;
    bool tried, started, initialized, imported, closed, clean, confirmed;
} link_state;

static bool link_authorized(int peer);
static void link_answer(const char *line, char *out);
// Private include generated from the dedicated maintenance transport. Reuse
// its encrypted peer list, MAC-bound PSA authentication and fresh challenges.
#include "lm_read.c"

extern void phy_pbus_workmode(void);

static uint32_t link_crc(const uint8_t *p, uint32_t n) {
    return esp_rom_crc32_le(0, p, n);
}

static bool intact(const iq_retained_t *h) {
    return iq_retained_busy(h) && link_crc(h->data, IQ_RETAINED_BYTES) == h->crc;
}

bool iq_link_live(void) {
    return radio.ready && iq_retained_busy(link_state.held) &&
           esp_timer_get_time() < link_state.expires && !lab_mode_reserved();
}

static bool link_authorized(int peer) {
    return iq_link_live() && peer == link_state.peer;
}

bool iq_link_polling(void) {
    return radio.ready;
}

static void link_close(void) {
    // Close the admission gate first. The queue is kept until reboot, even
    // on unregister failure, so a queued callback cannot touch freed storage.
    if (link_state.closed) return;
    bool ok = radio.ready && link_state.started && link_state.initialized && link_state.imported;
    bool registered = radio.ready;
    radio.ready = false;
    link_state.held = NULL;
    if (link_state.initialized) {
        if (registered && esp_now_unregister_recv_cb() != ESP_OK) ok = false;
        if (esp_now_deinit() != ESP_OK) ok = false;
        link_state.initialized = false;
    }
    if (link_state.imported) {
        if (psa_destroy_key(radio.key) != PSA_SUCCESS) ok = false;
        link_state.imported = false;
    }
    memset(radio.ticket, 0, sizeof(radio.ticket));
    if (link_state.started) {
        if (esp_wifi_stop() != ESP_OK) ok = false;
        link_state.started = false;
    }
    link_state.closed = true;
    link_state.clean = ok;
}

void iq_link_poll(const iq_retained_t *hold) {
    if (!radio.ready) return;
    if (link_state.held != hold || !iq_link_live()) link_close();
    else mode_bench_poll();
}

static bool restore_sta(void) {
    // Drop the manual RX-only PBUS override, then let IDF restart the MAC
    // and PHY. Neither esp_restart nor a fresh capture is a recovery path.
    phy_pbus_workmode();
    if (esp_wifi_set_promiscuous(false) != ESP_OK || esp_wifi_stop() != ESP_OK ||
        esp_wifi_set_mode(WIFI_MODE_STA) != ESP_OK || esp_wifi_start() != ESP_OK)
        return false;
    link_state.started = true;
    if (esp_wifi_set_ps(WIFI_PS_NONE) != ESP_OK ||
        esp_wifi_set_channel(11, WIFI_SECOND_CHAN_NONE) != ESP_OK) return false;
    mode_bench_init();
    return radio.ready && radio.id == LEAF && on_channel();
}

bool iq_link_command(const iq_retained_t *h, const char *line, void (*emit)(const char *)) {
    if (link_state.tried && !link_state.confirmed && !strncmp(line, "IHFREE", 6)) {
        emit("ERR IHOFF REQUIRED\n");
        return true;
    }
    bool off = !strncmp(line, "IHOFF", 5);
    if (!off && strncmp(line, "IHLINK", 6)) return false;
    if (!iq_retained_busy(h)) goto invalid;
    char key[48], prefix[80], response[116], leaf[13], info[256];
    snprintf(key, sizeof(key), "%s %u %08x", h->boot, (unsigned)h->round, (unsigned)h->crc);
    if (off) {
        snprintf(prefix, sizeof(prefix), "IHOFF %s", key);
        if (strcmp(prefix, line) || !link_state.tried) goto invalid;
        link_close();
        if (!link_state.clean) {
            emit("ERR IHOFF CLEANUP\n");
            return true;
        }
        link_state.confirmed = true;
        snprintf(response, sizeof(response), "@IHOFF 1 %s\n", key);
        emit(response);
        return true;
    }
    if (link_state.tried || lab_mode_reserved() ||
        !lab_mode_command("MINFO", false, info, sizeof(info))) goto invalid;
    hex_nonce(leaf, peer_mac(LEAF), 6);
    snprintf(prefix, sizeof(prefix), "@MODE 1 %s %s iq ", leaf, h->boot);
    if (strncmp(info, prefix, strlen(prefix))) goto invalid;
    char bridge[13];
    int peer;
    for (peer = 0; peer < 3; ++peer) {
        if (peer == LEAF) continue;
        hex_nonce(bridge, peer_mac(peer), 6);
        snprintf(prefix, sizeof(prefix), "IHLINK %s %s ", key, bridge);
        if (!strncmp(line, prefix, strlen(prefix))) break;
    }
    if (peer == 3) goto invalid;
    const char *cursor = line + strlen(prefix);
    uint32_t ttl;
    if (!iq_retained_number(&cursor, 0, &ttl) || ttl < 1000 || ttl > 30000 ||
        !intact(h)) goto invalid;
    link_state.tried = true;
    link_state.held = h;
    link_state.peer = peer;
    link_state.expires = esp_timer_get_time() + 1000LL * ttl;
    if (!restore_sta() || strcmp(radio.boot, h->boot) || !intact(h) || !iq_link_live()) {
        link_close();
        emit("ERR IHLINK RESTORE\n");
        return true;
    }
    snprintf(response, sizeof(response), "@IHLINK 1 %s %s %u READY\n", key, bridge, (unsigned)ttl);
    emit(response);
    return true;
invalid:
    emit(off ? "ERR IHOFF\n" : "ERR IHLINK\n");
    return true;
}

// A narrow sample test: separate IQB1 segment with a 48-byte payload budget.
// The host must first verify the pinned segment and explicitly bind this tag.
static char *wire_out;
static void copy_answer(const char *s) {
    snprintf(wire_out, BODY, "%s", s);
}

static void link_answer(const char *line, char *out) {
    const iq_retained_t *h = link_state.held;
    if (!iq_link_live()) return;
    if (!strncmp(line, "IHOLD ", 6) || !strncmp(line, "IHCHECK ", 8)) {
        wire_out = out;
        (void)iq_retained_command((iq_retained_t *)h, line, link_crc, copy_answer);
        wire_out = NULL;
        return;
    }
    enum { WIDTH = 48, HEAD = 36 };
    _Static_assert(2*(WIDTH+HEAD)+sizeof("@IHPART 1 \n") <= BODY, "LM1 IQB1 budget");
    char prefix[64];
    snprintf(prefix, sizeof(prefix), "IHPART %s %u %08x ", h->boot, (unsigned)h->round,
             (unsigned)h->crc);
    if (strncmp(line, prefix, strlen(prefix))) return;
    const char *hex = "0123456789abcdef";
    const char *tag = line + strlen(prefix);
    if (strspn(tag, hex) != 32 || tag[32] != ' ') return;
    const char *cursor = tag + 33;
    uint32_t index;
    if (!iq_retained_number(&cursor, 0, &index) || index > (IQ_RETAINED_BYTES-1u)/WIDTH ||
        !intact(h)) return;
    uint32_t offset = WIDTH * index;
    uint32_t bytes = IQ_RETAINED_BYTES - offset;
    if (bytes > WIDTH) bytes = WIDTH;
    uint8_t frame[HEAD+WIDTH] = {'I','Q','B','1'};
    for (unsigned i=0; i<16; ++i) {
        unsigned hi=(unsigned)(strchr(hex,tag[2*i])-hex);
        unsigned lo=(unsigned)(strchr(hex,tag[2*i+1])-hex);
        frame[4+i]=(uint8_t)((hi << 4) | lo);
    }
    iq_retained_u32(frame+20, index);
    iq_retained_u32(frame+24, offset);
    iq_retained_u32(frame+28, bytes);
    memcpy(frame+HEAD, h->data+offset, bytes);
    iq_retained_u32(frame+32, esp_rom_crc32_le(link_crc(frame,32),frame+HEAD,bytes));
    strcpy(out, "@IHPART 1 ");
    hex_nonce(out+strlen(out),frame,HEAD+bytes);
    strcat(out, "\n");
}
