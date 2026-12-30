#pragma once

#include "iq_tx_wire.h"

// Bench only. All functions except iq_tx_sent run on the wired command task.
// Absolute clock samples immediately around the driver API. Leave both at -1
// when a guard refuses submission before the call.
typedef struct {
    int64_t enter_us, return_us;
} iq_tx_submission_t;

typedef struct {
    int64_t (*now_us)(void);
    bool (*claim)(void);
    bool (*submit)(const iq_tx_frame_t *frame, int64_t latest_us, iq_tx_submission_t *call);
    bool (*home)(void);
} iq_tx_hooks_t;

void iq_tx_init(const uint8_t mac[6], const char *boot, iq_tx_hooks_t hooks);
bool iq_tx_command(const char *line, char *out, size_t size);
bool iq_tx_sent(bool ok);
bool iq_tx_reserved(void);
void iq_tx_cancel(void);
bool iq_tx_urgent(int64_t horizon_us);
void iq_tx_poll(void);
