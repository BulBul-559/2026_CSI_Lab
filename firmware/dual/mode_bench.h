#pragma once
#include <stdbool.h>
#include <stddef.h>

// Isolated maintenance builds only. No ADC, CSI, mixed control or forwarding
// while maintenance owns CH11. WBR is accepted by the wired loop exclusively.
void mode_bench_init(void);
void mode_bench_poll(void);
bool mode_bench_bridge_busy(void);
void mode_bench_bridge(const char *line, char *out, size_t capacity);
