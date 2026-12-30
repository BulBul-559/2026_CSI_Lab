// Opt-in S31 IQB1 bench, called only by the original UART task. Single owner,
// one PSRAM snapshot. ACKs are sent after the host verifies a durable copy.
#include "esp_random.h"
#define QB_PAIRS 8257536u
#define QB_BYTES (2u * QB_PAIRS)
#define QB_BLOCK 16384u
#define QB_COUNT (QB_BYTES / QB_BLOCK)
_Static_assert(QB_COUNT == 1008u && QB_BYTES % QB_BLOCK == 0, "IQB1 geometry");

static struct {
    uint8_t *raw;
    uint8_t tag[16];
    char name[33], crc[9];
    uint8_t sent[QB_COUNT / 8];
    unsigned unique;
    int64_t activation, idle, absolute;
    uint32_t challenge;
    bool saved;
} qb;

static void qb_release(bool saved) {
    free(qb.raw);
    qb.raw = NULL;
    qb.saved = saved;
    qb.activation = 0;
}

static bool qb_held(void) {
    if (qb.raw) {
        int64_t now = esp_timer_get_time();
        if (now >= qb.idle || now >= qb.absolute) qb_release(false);
    }
    return qb.raw != NULL;
}

static void qb_read(unsigned index) {
    // IQB1: magic[4], tag[16], index, byte_offset, bytes, CRC32; little endian.
    uint8_t header[36];
    memcpy(header, "IQB1", 4);
    memcpy(header + 4, qb.tag, sizeof(qb.tag));
    uint32_t fields[] = {index, index * QB_BLOCK, QB_BLOCK};
    memcpy(header + 20, fields, sizeof(fields));
    uint8_t *chunk = qb.raw + fields[1];
    uint32_t crc = esp_rom_crc32_le(esp_rom_crc32_le(0, header, 32), chunk, QB_BLOCK);
    memcpy(header + 32, &crc, 4);
    send_bytes(header, sizeof(header));
    send_bytes(chunk, QB_BLOCK);
    uint8_t mask = (uint8_t)(1u << (index % 8));
    if (!(qb.sent[index / 8] & mask)) {
        qb.sent[index / 8] |= mask;
        ++qb.unique;
    }
    qb.idle = esp_timer_get_time() + 12000000;
}

static void qb_capture(const char *name, char *reply, size_t capacity) {
    if (strlen(name) != 32 || !strcmp(qb.name, name) || strspn(name, "0123456789abcdef") != 32)
        return;
    const char *alphabet = "0123456789abcdef";
    memcpy(qb.name, name, 33);
    for (unsigned i = 0; i < 16; ++i) {
        unsigned hi = strchr(alphabet, name[2*i]) - alphabet;
        unsigned lo = strchr(alphabet, name[2*i+1]) - alphabet;
        qb.tag[i] = (uint8_t)(hi * 16 + lo);
    }
    qb.saved = false;
    qb.unique = 0;
    memset(qb.sent, 0, sizeof(qb.sent));
    qb.raw = heap_caps_malloc(QB_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!qb.raw) {
        snprintf(reply, capacity, "ERR ALLOC\n");
        return;
    }
    unsigned nodes = 0, backlog_high = 0, clock_pairs = 0;
    int64_t elapsed = 0;
    const char *fault = capture(qb.raw, QB_BYTES, &nodes, &elapsed, &clock_pairs, &backlog_high);
    if (fault) {
        qb_release(false);
        snprintf(reply, capacity, "ERR %s\n", fault);
        return;
    }
    uint32_t crc = esp_rom_crc32_le(0, qb.raw, QB_BYTES);
    snprintf(qb.crc, sizeof(qb.crc), "%08" PRIx32, crc);
    int64_t now = esp_timer_get_time();
    qb.absolute = now + 180000000;
    qb.idle = now + 12000000;
    snprintf(reply, capacity, "@IQB1 HELD %s DATA %u %s %u %u %" PRId64 " %u\n",
             qb.name, QB_PAIRS, qb.crc, nodes, backlog_high, elapsed, clock_pairs);
}

static bool qb_command(const char *line, char *reply, size_t capacity) {
    bool held = qb_held();
    if (!held && strncmp(line, "QB", 2)) return false;
    snprintf(reply, capacity, "ERR IQB1\n");
    if (!held && !strcmp(line, "QBINFO")) {
        if (heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) >= QB_BYTES) {
            qb.challenge = esp_random();
            qb.activation = esp_timer_get_time() + 5000000;
            snprintf(reply, capacity, "@IQB1 READY %08" PRIx32 " %u %u %u 12000 180000\n",
                     qb.challenge, QB_PAIRS, QB_BLOCK, QB_COUNT);
        } else {
            snprintf(reply, capacity, "ERR ALLOC\n");
        }
    } else if (!held && !strncmp(line, "QBCAP ", 6)) {
        char prefix[20];
        snprintf(prefix, sizeof(prefix), "QBCAP %08" PRIx32 " ", qb.challenge);
        bool armed = qb.activation > esp_timer_get_time();
        qb.activation = 0;
        if (armed && !strncmp(line, prefix, strlen(prefix)))
            qb_capture(line + strlen(prefix), reply, capacity);
    } else if (held && !strncmp(line, "QBGET ", 6) && strlen(line) == 43 &&
               !memcmp(line + 6, qb.name, 32) && line[38] == ' ' &&
               strspn(line + 39, "0123456789") == 4) {
        unsigned n = 0;
        for (unsigned i = 39; i < 43; ++i) n = n * 10 + (line[i] - '0');
        if (n < QB_COUNT) {
            qb_read(n);
            return true;
        }
    } else if (held && !strncmp(line, "QBQUIT ", 7) && !strcmp(line + 7, qb.name)) {
        qb_release(false);
        snprintf(reply, capacity, "@IQB1 ABANDONED %s\n", qb.name);
    } else if ((held || qb.saved) && qb.unique == QB_COUNT &&
               !strncmp(line, "QBSAVE ", 7) && strlen(line) == 48 &&
               !memcmp(line + 7, qb.name, 32) && line[39] == ' ' &&
               !strcmp(line + 40, qb.crc)) {
        if (held) qb_release(true);
        snprintf(reply, capacity, "@IQB1 SAVED %s %s\n", qb.name, qb.crc);
    }
    send_bytes(reply, strlen(reply));
    return true;
}
