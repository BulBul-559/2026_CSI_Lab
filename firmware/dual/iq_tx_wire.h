#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

// UART provisions the expected single-use 32-byte tag out of band. Its
// receipt only identifies a timing opportunity. It is never a transmit grant.
// All wire fields are octets except round_id (little endian on C5 and S31).
typedef struct __attribute__((packed)) {
    uint8_t magic[4];
    uint8_t kind, channel, slot, seq;
    uint32_t round_id;
    uint8_t source[6];
    uint8_t token[32];
} iq_tx_frame_t;
_Static_assert(sizeof(iq_tx_frame_t) == 50, "IQB1 wire layout");

// The receiver additionally checks the actual source MAC, broadcast
// destination, radio channel, local lease and one-shot latch before use.
static inline bool iq_tx_anchor(const uint8_t *data, size_t n, const uint8_t source[6],
                                uint32_t round_id, const uint8_t token[32]) {
    if (!data || !source || !round_id || !token || n != sizeof(iq_tx_frame_t)) return false;
    iq_tx_frame_t f;
    memcpy(&f, data, sizeof(f));
    if (memcmp(f.magic, "IQB1", 4) || f.kind != 'R' || f.channel != 11 ||
        f.slot || f.seq || f.round_id != round_id || memcmp(f.source, source, 6)) return false;
    volatile uint8_t diff = 0;
    uint8_t nonzero = 0;
    for (size_t i = 0; i < sizeof(f.token); ++i) {
        diff |= f.token[i] ^ token[i];
        nonzero |= token[i];
    }
    return !diff && nonzero;
}
