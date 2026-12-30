// Private C5 retained-radio candidate. Only called from the UART task.
#pragma once
#include "iq_retained.h"

bool iq_link_command(const iq_retained_t *hold, const char *line, void (*emit)(const char *));
void iq_link_poll(const iq_retained_t *hold);
bool iq_link_live(void);
bool iq_link_polling(void);
