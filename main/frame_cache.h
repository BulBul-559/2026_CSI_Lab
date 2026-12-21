#pragma once

#include "esp_heap_caps.h"

// A session asks for up to 1024 matched packets. Allow the same 20% burst
// margin as the host, independently on each receiver. Never use the special
// PULL indices 65534 (clear) or 65535 (query) for data.
enum {
    CACHE_TARGET = 1024,
    CACHE_SLOTS = CACHE_TARGET + CACHE_TARGET / 5,
    CACHE_INTERNAL_SLOTS = 128,
    CACHE_INTERNAL_RESERVE = 24 * 1024,
    CACHE_CLEAR = 65534,
    CACHE_QUERY = 65535,
};
_Static_assert(CACHE_SLOTS < CACHE_CLEAR, "cache index overlaps control words");
_Static_assert(sizeof(frame_t) == 540, "existing relay wire format changed");

// The application task owns this storage. The Wi-Fi callback only writes
// complete frame_t values to its existing internal queue.
static frame_t *external_cache;
static frame_t *internal_cache[CACHE_INTERNAL_SLOTS];
static unsigned capacity, used;

static void init_frame_cache(void)
{
#if defined(CONFIG_IDF_TARGET_ESP32C5) && defined(CONFIG_SPIRAM)
    const size_t bytes = CACHE_SLOTS * sizeof(frame_t);
    const uint32_t caps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;
    if (heap_caps_get_largest_free_block(caps) < bytes) return;
    // One allocation for the lifetime of this receiver. An ARM retry or
    // channel change cannot free a PSRAM block in use by another session.
    void *pool = heap_caps_malloc(bytes, caps);
    if (!pool) return;

    // In addition to the IDF boot test, exercise the whole allocated span.
    // Write the entire span before reading it back to expose address aliasing.
    volatile uint32_t *words = pool;
    for (size_t i = 0; i < bytes / sizeof(*words); ++i)
        words[i] = 0xa55ac33cu ^ (uint32_t)i;
    for (size_t i = 0; i < bytes / sizeof(*words); ++i) {
        if (words[i] != (0xa55ac33cu ^ (uint32_t)i)) {
            // Do not return suspect memory to the allocator.
            return;
        }
    }
    external_cache = pool;
#endif
}

static void reserve_frame_cache(void)
{
    used = 0;
    if (external_cache) {
        capacity = CACHE_SLOTS;
        return;
    }
    // Missing PSRAM or a failed allocation: preserve the smaller legacy
    // cache, and advertise only the slots actually obtained.
    const uint32_t caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
    while (capacity < CACHE_INTERNAL_SLOTS &&
           heap_caps_get_free_size(caps) >= CACHE_INTERNAL_RESERVE + sizeof(frame_t)) {
        frame_t *slot = heap_caps_malloc(sizeof(frame_t), caps);
        if (!slot) break;
        if (heap_caps_get_free_size(caps) < CACHE_INTERNAL_RESERVE) {
            heap_caps_free(slot);
            break;
        }
        internal_cache[capacity++] = slot;
    }
}

static void release_frame_cache(void)
{
    if (!external_cache) {
        while (capacity) heap_caps_free(internal_cache[--capacity]);
    }
    capacity = used = 0;
}

static frame_t *cache_slot(unsigned index)
{
    return external_cache ? &external_cache[index] : internal_cache[index];
}

// The old relay computes the UART CRC *after* the wireless transfer. Keep a
// second CRC in the four unused bytes at the end of buf while in PSRAM, so
// corrupted cached data cannot acquire a fresh, apparently valid UART CRC.
static uint32_t frame_crc(const frame_t *frame)
{
    return esp_rom_crc32_le(0, (const uint8_t *)frame,
                            offsetof(frame_t, buf) + frame->len);
}

static bool store_frame(frame_t *frame)
{
    if (used >= capacity || !frame->len || frame->len > 508 || frame->bad)
        return false;
    uint32_t crc = frame_crc(frame);
    memcpy(frame->buf + 508, &crc, sizeof(crc));
    *cache_slot(used++) = *frame;
    return true;
}

static bool read_frame(unsigned index, frame_t *out)
{
    if (index >= used) return false;
    *out = *cache_slot(index);
    if (!out->len || out->len > 508) return false;
    uint32_t stored;
    memcpy(&stored, out->buf + 508, sizeof(stored));
    return stored == frame_crc(out);
}
