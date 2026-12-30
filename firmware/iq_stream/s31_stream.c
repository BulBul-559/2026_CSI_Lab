// Optional, wired-only 2462 MHz / IQ8 bench. No HTTP, UDP command listener or RF TX.
// Only the UART lease holder can set the receiving NIC's unicast hardware address.
#include "s31_stream.h"
#include "driver/uart.h"
#include "esp_eth.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { SLOTS = 32, PREFIX = 42, HEADER_SIZE = 32, PAYLOAD = ST_PAIRS * 2 };
typedef struct {
    uint8_t bytes[PREFIX + HEADER_SIZE + PAYLOAD];
} frame_t;

static frame_t *ring;
static esp_eth_handle_t ethernet;
static TaskHandle_t tx;
static _Atomic unsigned link_mbps, head, tail, sent;
static _Atomic bool offline, tx_failed;
static uint8_t local_mac[6];
static unsigned base, staged, partial, target, challenge;
static int64_t expires, began, watchdog, next_poll;
static char stop[24], keep[24], command[24];
static size_t used;

// One 4032-byte DMA completion releases three frames at once. Pace the
// Ethernet submissions on the TX core, never the DMA callback/capture core.
// At 20 MSa/s one pair spans 1/20 us. Keep that fractional phase across
// batches and cap catch-up after a scheduling pause or a MAC retry.
_Static_assert(ST_RATE == 20000000u && ST_PAIRS == 672u, "Review ESR2 pacing");
typedef struct {
    int64_t due_pairs;
    int64_t earliest_us;
} st_pacer_t;

static inline int64_t st_due_us(const st_pacer_t *p) {
    int64_t due = (p->due_pairs + 19) / 20;
    return due > p->earliest_us ? due : p->earliest_us;
}

static inline void st_submitted(st_pacer_t *p, int64_t start_us) {
    if (!p->due_pairs) p->due_pairs = start_us * 20;
    p->due_pairs += ST_PAIRS;
    p->earliest_us = start_us + 20;
}

static void on_link(void *arg, esp_event_base_t event, int32_t id, void *data) {
    if (id == ETHERNET_EVENT_START) return;
    unsigned rate = 0;
    eth_speed_t speed;
    if (id == ETHERNET_EVENT_CONNECTED &&
        esp_eth_ioctl(ethernet, ETH_CMD_G_SPEED, &speed) == ESP_OK)
        rate = speed == ETH_SPEED_1000M ? 1000 : speed == ETH_SPEED_100M ? 100 : 10;
    atomic_store(&link_mbps, rate);
    if (rate != 1000) atomic_store(&tx_failed, true);
}

static esp_err_t setup_link(void) {
    // Generated solely from the CSI hardware configuration. No keys or sockets.
#define TRY(call) do { esp_err_t e_ = (call); if (e_ != ESP_OK) return e_; } while (0)
#include "s31_phy.inc"
    TRY(esp_eth_ioctl(ethernet, ETH_CMD_G_MAC_ADDR, local_mac));
    TRY(esp_event_handler_register(ETH_EVENT, ESP_EVENT_ANY_ID, on_link, NULL));
    return esp_eth_start(ethernet);
#undef TRY
}

static void sender(void *arg) {
    st_pacer_t pace = {0};
    if (setup_link() != ESP_OK) {
        atomic_store(&offline, true);
        vTaskDelete(NULL);
        return;
    }
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        for (;;) {
            unsigned pos = atomic_load_explicit(&tail, memory_order_relaxed);
            if (pos == atomic_load_explicit(&head, memory_order_acquire)) break;
            if (!atomic_load(&tx_failed)) {
                frame_t *frame = ring + pos % SLOTS;
                if (pos == base) pace = (st_pacer_t){0};
                const int64_t due = st_due_us(&pace);
                int64_t start = esp_timer_get_time();
                while (start < due) {
                    esp_rom_delay_us((unsigned)(due - start));
                    start = esp_timer_get_time();
                }
                // Bounded MAC queue contention. ESP_ERR_NO_MEM did not enqueue.
                const int64_t deadline = start + 120;
                esp_err_t rc;
                do {
                    rc = esp_eth_transmit(ethernet, frame->bytes, sizeof(*frame));
                    if (rc != ESP_ERR_NO_MEM) break;
                    esp_rom_delay_us(2);
                    start = esp_timer_get_time();
                } while (start < deadline);
                if (rc != ESP_OK)
                    atomic_store(&tx_failed, true);
                else {
                    st_submitted(&pace, start);
                    atomic_fetch_add(&sent, 1);
                }
            }
            atomic_store_explicit(&tail, pos + 1, memory_order_release);
        }
    }
}

static void ipv4_udp(const uint8_t *peer) {
    // 1,376-byte ESR2 datagrams. DF, TTL=1, direct cable only. IPv4 UDP checksum absent.
    uint8_t prefix[PREFIX] = {
        [12] = 8, 0, 0x45, 0, 5, 124, 0, 0, 0x40, 0, 1, 17, 0, 0,
        169, 254, 195, 90, 169, 254, 195, 89,
        ST_PORT >> 8, ST_PORT & 255, ST_PORT >> 8, ST_PORT & 255, 5, 104, 0, 0
    };
    memcpy(prefix, peer, 6);
    memcpy(prefix + 6, local_mac, 6);
    unsigned sum = 0;
    for (unsigned i = 14; i < 34; i += 2) sum += prefix[i] * 256 + prefix[i + 1];
    while (sum >> 16) sum = (sum & 65535) + (sum >> 16);
    prefix[24] = (uint8_t)(~sum >> 8);
    prefix[25] = (uint8_t)~sum;
    for (unsigned i = 0; i < SLOTS; ++i) {
        uint8_t *packet = ring[i].bytes;
        memcpy(packet, prefix, sizeof(prefix));
        memcpy(packet + PREFIX, "ESR2\2\0\10\0", 8);
        uint32_t rate = ST_RATE;
        memcpy(packet + PREFIX + 8, &challenge, 4);
        memcpy(packet + PREFIX + 12, &rate, 4);
    }
}

void st_info(char *reply, size_t capacity) {
    if (!tx && !atomic_load(&offline)) {
        ring = heap_caps_malloc(SLOTS * sizeof(*ring), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        if (!ring || xTaskCreatePinnedToCore(sender, "st_net", 4096, NULL, 20, &tx, 0) != pdPASS) {
            free(ring);
            atomic_store(&offline, true);
        }
    }
    unsigned speed = atomic_load(&link_mbps);
    if (atomic_load(&offline)) {
        snprintf(reply, capacity, "ERR NET\n");
        return;
    }
    challenge = esp_random() | 1u;
    expires = esp_timer_get_time() + 8000000;
    snprintf(reply, capacity, "@ESR2 1 READY %08x %u 2462000000 20000000 10\n", challenge, speed);
}

static bool address(const char *text, uint8_t *bytes) {
    const char *digits = "0123456789abcdef";
    unsigned any = 0;
    for (unsigned i = 0; i < 6; ++i) {
        const char *hi = strchr(digits, text[2*i]);
        const char *lo = strchr(digits, text[2*i + 1]);
        if (!hi || !lo) return false;
        bytes[i] = (hi - digits) * 16 + (lo - digits);
        any |= bytes[i];
    }
    return any && !(bytes[0] & 1) && memcmp(bytes, local_mac, 6);
}

uint32_t st_epoch(void) { return challenge; }

bool st_late(const char *line) {
    // A final heartbeat can cross END in flight. Do not leave a stale reply
    // in front of the host's mandatory post-stop identity check.
    return *keep && (!strcmp(line, keep) || !strcmp(line, stop));
}

unsigned st_prepare(const char *line) {
    int64_t now = esp_timer_get_time();
    bool authorized = now < expires;
    expires = 0; // Consume once even if the command is malformed.
    if (!authorized || atomic_load(&offline) || atomic_load(&link_mbps) != 1000 ||
        atomic_load(&head) != atomic_load(&tail)) return 0;

    char expected[24];
    snprintf(expected, sizeof(expected), "STSTART %08x ", challenge);
    size_t n = strlen(expected);
    uint8_t peer[6];
    if (strncmp(line, expected, n) || strlen(line) < n + 14 || line[n+12] != ' ' ||
        !address(line + n, peer)) return 0;
    const char *str = line + n + 13;
    unsigned seconds = 0;
    if (!strcmp(str, "10")) seconds = 10;
    else if (*str >= '1' && *str <= '9' && !str[1]) seconds = *str - '0';
    if (!seconds || seconds > ST_SECONDS) return 0;
    ipv4_udp(peer);
    snprintf(stop, sizeof(stop), "STSTOP %08x", challenge);
    snprintf(keep, sizeof(keep), "STKEEP %08x", challenge);
    target = seconds * ST_RATE / ST_PAIRS;
    staged = base = atomic_load(&head);
    atomic_store(&sent, 0);
    atomic_store(&tx_failed, false);
    used = partial = 0;
    next_poll = began = 0;
    watchdog = now + 2000000;
    return target * ST_PAIRS;
}

const char *st_poll(void) {
    if (atomic_load(&tx_failed)) return "TX_DROP";
    int64_t now = esp_timer_get_time();
    if (!began) began = now; // Software time immediately after PARLIO starts.
    if (now < next_poll) return NULL;
    next_poll = now + 2000;
    if (now >= watchdog) return "LEASE";
    if (now - began > (int64_t)target * ST_PAIRS / 20 + 100000) return "TIMEOUT";
    if (atomic_load(&link_mbps) != 1000) return "LINK";
    uint8_t input[48];
    int n = uart_read_bytes(UART_NUM_0, input, sizeof(input), 0);
    if (n < 0) return "UART";
    for (int i = 0; i < n; ++i) {
        if (input[i] == '\n') {
            command[used] = 0;
            used = 0;
            if (!strcmp(command, stop)) return "CANCELLED";
            if (strcmp(command, keep)) return "UART";
            watchdog = now + 2000000;
        } else if (input[i] < 32 || input[i] > 126 || used + 1 >= sizeof(command)) {
            return "UART";
        } else command[used++] = input[i];
    }
    return NULL;
}

const char *st_stage(const uint8_t *src, unsigned bytes) {
    unsigned slots = (partial + bytes + PAYLOAD - 1) / PAYLOAD;
    if (staged - atomic_load_explicit(&tail, memory_order_acquire) + slots > SLOTS)
        return "RING_FULL";
    while (bytes) {
        uint8_t *p = ring[staged % SLOTS].bytes + PREFIX;
        if (!partial) {
            uint64_t index = (staged - base) * ST_PAIRS;
            uint64_t stamp = began + index / 20;
            memcpy(p + 16, &index, 8);
            memcpy(p + 24, &stamp, 8);
        }
        unsigned copy = bytes < PAYLOAD - partial ? bytes : PAYLOAD - partial;
        memcpy(p + HEADER_SIZE + partial, src, copy);
        partial += copy;
        bytes -= copy;
        src += copy;
        if (partial == PAYLOAD) {
            ++staged;
            partial = 0;
        }
    }
    return NULL;
}

void st_publish(void) {
    // Commit only after the second DMA overtake check in the sampling task.
    atomic_store_explicit(&head, staged, memory_order_release);
    xTaskNotifyGive(tx);
}

void st_finish(const char *fault, unsigned backlog, char *reply, size_t capacity) {
    int64_t stop_at = esp_timer_get_time();
    unsigned produced = atomic_load(&head);
    while (atomic_load(&tail) != produced) {
        if (esp_timer_get_time() - stop_at >= 250000) {
            atomic_store(&offline, true);
            fault = "DRAIN";
            break;
        }
        vTaskDelay(1);
    }
    unsigned count = atomic_load(&sent);
    if (!fault && (atomic_load(&tx_failed) || count != target || produced - base != target))
        fault = "TX_DROP";
    snprintf(reply, capacity, "@ESR2 1 END %08x %s %u %u %u %u\n", challenge,
             fault ? fault : "OK", (produced-base)*ST_PAIRS, count,
             began ? (unsigned)(stop_at-began) : 0u, backlog);
}
