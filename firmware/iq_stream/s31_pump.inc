// Included after send_bytes in the isolated S31 IQ slot. This task keeps
// exclusive ownership of the PARLIO unit for the entire bounded operation.
static bool stream_command(const char *line, char *reply, size_t capacity) {
    if (st_late(line)) return true;
    if (!strcmp(line, "STINFO")) {
        st_info(reply, capacity);
    } else if (!strncmp(line, "STSTART ", 8)) {
        unsigned pairs = st_prepare(line);
        if (!pairs) {
            send_bytes("ERR STREAM\n", 11);
            return true;
        }
        snprintf(reply, capacity, "@ESR2 1 START %08lx %u\n", (unsigned long)st_epoch(), pairs);
        send_bytes(reply, strlen(reply));
        unsigned nodes = 0, clock_pairs = 0, backlog_max = 0;
        int64_t elapsed = 0;
        const char *fault = capture(NULL, 2 * pairs, &nodes, &elapsed, &clock_pairs, &backlog_max);
        st_finish(fault, backlog_max, reply, capacity);
        uart_flush_input(UART_NUM_0);
    } else {
        return false;
    }
    send_bytes(reply, strlen(reply));
    return true;
}
