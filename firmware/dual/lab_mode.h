#pragma once
#include <stdbool.h>
#include <stddef.h>

// Management is called serially from the wired command task. Do not forward
// these lines from UDP or the radio. Authorization belongs to the wired lease.
void lab_mode_init(void);
bool lab_mode_command(const char *line, bool idle, char *out, size_t capacity);
void lab_mode_sent(void);
bool lab_mode_reserved(void);
