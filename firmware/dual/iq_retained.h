// C5 single-owner bench. All calls run on the command task after DMA stops.
// The allocation may also contain scratch space. Only its IQ prefix is measured.
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

enum {
    IQ_RETAINED_BYTES = 2 * 179456,
    IQ_RETAINED_MAX_BLOCK = 4096,
};

typedef uint32_t (*iq_retained_crc_fn)(const uint8_t *, uint32_t);
typedef struct {
    uint8_t *data;
    uint32_t round, crc;
    bool uart_done;
    char boot[17];
} iq_retained_t;

// Deliberately carries neither the sample address nor any sample contents.
typedef struct {
    uint32_t bytes, original_crc, observed_crc;
    bool uart_done, intact;
} iq_retained_status_t;

static inline bool iq_retained_busy(const iq_retained_t *hold) {
    return hold && hold->data;
}

static inline bool iq_retained_identity(const iq_retained_t *hold,
                                        const char *boot, uint32_t round) {
    return iq_retained_busy(hold) && round == hold->round && boot &&
           strncmp(boot, hold->boot, sizeof(hold->boot)) == 0;
}

// The caller transfers the original allocation once, never a copy. A UART
// fault after a valid capture still pins the buffer for local diagnosis.
static inline bool iq_retained_take(iq_retained_t *hold, const char *boot,
                                    uint32_t round, void *data, size_t bytes,
                                    uint32_t crc, bool verified, bool uart_done) {
    if (!hold || hold->data || !verified || !boot || !round || round > INT32_MAX ||
        !data || bytes != IQ_RETAINED_BYTES) return false;
    for (unsigned i = 0; i < 16; ++i) {
        char c = boot[i];
        if (!(('0' <= c && c <= '9') || ('a' <= c && c <= 'f'))) return false;
    }
    if (boot[16]) return false;
    memcpy(hold->boot, boot, sizeof(hold->boot));
    hold->round = round;
    hold->crc = crc;
    hold->uart_done = uart_done;
    hold->data = data;
    return true;
}

// Read-only local evidence. "uart_done" means the board drained its FIFO,
// never that a host received, persisted or verified the snapshot.
static inline bool iq_retained_status(const iq_retained_t *hold,
                                      const char *boot, uint32_t round,
                                      iq_retained_crc_fn crc, iq_retained_status_t *out) {
    if (!out) return false;
    *out = (iq_retained_status_t){0};
    if (!crc || !iq_retained_identity(hold, boot, round)) return false;
    out->bytes = IQ_RETAINED_BYTES;
    out->original_crc = hold->crc;
    out->observed_crc = crc(hold->data, IQ_RETAINED_BYTES);
    out->uart_done = hold->uart_done;
    out->intact = out->original_crc == out->observed_crc;
    return true;
}

// A block CRC is only an observation of this byte range. In particular a
// matching range cannot establish integrity of the rest of the snapshot.
static inline bool iq_retained_block_crc(const iq_retained_t *hold,
                                         const char *boot, uint32_t round,
                                         uint32_t offset, uint32_t length,
                                         iq_retained_crc_fn crc, uint32_t *out) {
    if (!out) return false;
    *out = 0;
    if (!crc || !iq_retained_identity(hold, boot, round) ||
        !length || length > IQ_RETAINED_MAX_BLOCK || ((offset | length) & 1u) ||
        offset > IQ_RETAINED_BYTES - length) return false;
    *out = crc(hold->data + offset, length);
    return true;
}

static inline bool iq_retained_number(const char **cursor, char end, uint32_t *value) {
    const char *p = *cursor;
    if (*p < '0' || *p > '9' || (*p == '0' && p[1] != end)) return false;
    uint32_t n = 0;
    while (*p != end) {
        if (*p < '0' || *p > '9') return false;
        unsigned digit = (unsigned)(*p++ - '0');
        if (n > (UINT32_MAX - digit) / 10u) return false;
        n = n * 10u + digit;
    }
    *cursor = end ? p + 1 : p;
    *value = n;
    return true;
}

static inline void iq_retained_u32(uint8_t *p, uint32_t value) {
    for (unsigned i = 0; i < 4; ++i) p[i] = (uint8_t)(value >> (8u * i));
}

// UART only. The host supplies the IQB1 correlation tag and checks IHOLD
// before and after reading. A block CRC alone cannot verify the entire segment.
static inline bool iq_retained_get(const iq_retained_t *hold, const char *line,
                                   uint32_t (*update)(uint32_t, const uint8_t *, uint32_t),
                                   bool (*send_frame)(const void *, size_t),
                                   void (*emit)(const char *)) {
    if (strncmp(line, "IHGET", 5)) return false;
    if (!iq_retained_busy(hold)) goto invalid;
    char prefix[64];
    int n = snprintf(prefix, sizeof(prefix), "IHGET %s %u %08x ", hold->boot,
                     (unsigned)hold->round, (unsigned)hold->crc);
    if (n <= 0 || (size_t)n >= sizeof(prefix) || strncmp(line, prefix, (size_t)n))
        goto invalid;
    const char *tag = line + n;
    const char *digits = "0123456789abcdef";
    if (strspn(tag, digits) != 32 || tag[32] != ' ') goto invalid;
    const char *cursor = tag + 33;
    uint32_t index;
    if (!iq_retained_number(&cursor, 0, &index) ||
        index > (IQ_RETAINED_BYTES - 1u) / IQ_RETAINED_MAX_BLOCK) goto invalid;

    uint8_t header[36] = {'I', 'Q', 'B', '1'};
    for (unsigned i = 0; i < 16; ++i) {
        unsigned hi = (unsigned)(strchr(digits, tag[2*i]) - digits);
        unsigned lo = (unsigned)(strchr(digits, tag[2*i+1]) - digits);
        header[4+i] = (uint8_t)((hi << 4) | lo);
    }
    uint32_t offset = index * IQ_RETAINED_MAX_BLOCK;
    uint32_t length = IQ_RETAINED_BYTES - offset;
    if (length > IQ_RETAINED_MAX_BLOCK) length = IQ_RETAINED_MAX_BLOCK;
    const uint8_t *block = hold->data + offset;
    iq_retained_u32(header + 20, index);
    iq_retained_u32(header + 24, offset);
    iq_retained_u32(header + 28, length);
    iq_retained_u32(header + 32, update(update(0, header, 32u), block, length));
    // A partial write must not append ASCII or trigger automatic retransmission.
    if (send_frame(header, sizeof(header))) (void)send_frame(block, length);
    return true;
invalid:
    emit("ERR IHGET\n");
    return true;
}

// Wired commands only. The existing UART parser has already bounded and
// validated the ASCII line. SAVED is a host declaration, not a storage probe.
static inline bool iq_retained_command(iq_retained_t *hold, const char *line,
                                       iq_retained_crc_fn crc, void (*emit)(const char *)) {
    if (strncmp(line, "IH", 2)) return false;
    if (!iq_retained_busy(hold)) {
        emit("ERR IH EMPTY\n");
        return true;
    }
    char prefix[80], response[128];
    uint32_t round = hold->round;
    const char *boot = hold->boot;
    unsigned id = (unsigned)round;
    iq_retained_status_t status;
    snprintf(prefix, sizeof(prefix), "IHOLD %s %u", boot, id);
    if (!strcmp(line, prefix)) {
        if (!iq_retained_status(hold, boot, round, crc, &status)) {
            emit("ERR IH STATE\n");
            return true;
        }
        snprintf(response, sizeof(response), "@IHOLD 1 %s %u %s %u %08x %08x %u\n",
                 boot, id, !status.intact ? "CHANGED" : status.uart_done ? "DRAINED" : "PARTIAL",
                 (unsigned)status.bytes, (unsigned)status.original_crc,
                 (unsigned)status.observed_crc, (unsigned)status.uart_done);
        emit(response);
        return true;
    }
    snprintf(prefix, sizeof(prefix), "IHCHECK %s %u ", boot, id);
    size_t n = strlen(prefix);
    if (!strncmp(line, prefix, n)) {
        const char *p = line + n;
        uint32_t offset, length, observed;
        if (!iq_retained_number(&p, ' ', &offset) || !iq_retained_number(&p, 0, &length) ||
            !iq_retained_block_crc(hold, boot, round, offset, length, crc, &observed)) {
            emit("ERR IH RANGE\n");
            return true;
        }
        snprintf(response, sizeof(response), "@IHCHECK 1 %s %u %u %u %08x\n",
                 boot, id, (unsigned)offset, (unsigned)length, (unsigned)observed);
        emit(response);
        return true;
    }
    snprintf(prefix, sizeof(prefix), "IHFREE %s %u %08x ", boot, id, (unsigned)hold->crc);
    n = strlen(prefix);
    if (!strncmp(line, prefix, n) &&
        (!strcmp(line + n, "SAVED") || !strcmp(line + n, "DISCARD"))) {
        bool saved = !strcmp(line + n, "SAVED");
        if (saved && (!iq_retained_status(hold, boot, round, crc, &status) ||
                      !status.uart_done || !status.intact)) {
            emit("ERR IH UNSAVED\n");
            return true;
        }
        snprintf(response, sizeof(response), "@IHFREE 1 %s %u %08x %s\n",
                 boot, id, (unsigned)hold->crc, saved ? "RELEASED" : "DISCARDED");
        free(hold->data);
        *hold = (iq_retained_t){0};
        emit(response);
        return true;
    }
    emit("ERR IH ARG\n");
    return true;
}
