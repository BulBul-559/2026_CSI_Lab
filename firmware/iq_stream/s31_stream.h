// S31 opt-in bench only. Sampling stays in the existing IQ slot.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define ST_PAIRS 672u
#define ST_RATE 20000000u
#define ST_PORT 55031u
#define ST_SECONDS 10u

// All entry points except the sender task run on the existing UART/capture task.
void st_info(char *reply, size_t capacity);
unsigned st_prepare(const char *command);
uint32_t st_epoch(void);
bool st_late(const char *line);
const char *st_poll(void);
const char *st_stage(const uint8_t *src, unsigned bytes);
void st_publish(void);
void st_finish(const char *fault, unsigned backlog, char *reply, size_t capacity);
