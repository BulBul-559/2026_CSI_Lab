"""Optional C5 tail diagnostics. Only post-failure UART reads."""

from .iq_overlay import _once

MARKER = "@ITRACE 1 "
FIRST_MARKER = "@IFIRST 1 "


def verify(receiver: str, probe: bytes, image: bytes) -> bool:
    expected = "iq8_trace_reply(line);" in receiver
    if any(
        has_marker != expected
        for has_marker in (
            MARKER.encode() in probe,
            MARKER.encode() in image,
            b"ERR ITRACE EMPTY" in image,
        )
    ):
        raise ValueError("Tail trace sources and image disagree")
    first = "iq8_first_reply(line);" in receiver
    if (first and not expected) or any(
        present != first
        for present in (
            FIRST_MARKER.encode() in probe,
            FIRST_MARKER.encode() in image,
            b"ERR IFIRST EMPTY" in image,
        )
    ):
        raise ValueError("First match sources and image disagree")
    return expected


# The balance plan already keeps the 16 job records in static DRAM. Samples
# are still freed, so record their staging locations before cleanup. A non-RTC
# availability bit prevents a stale RTC result from surviving a restart.
TRACE = r"""
static uint32_t iq8_trace_mask;

static void iq8_trace_keep(const uint16_t *out, size_t total) {
    const iq8_chain_result_t *r = &iq8_chain_result;
    uint32_t mask = 1u << 16;
    for (unsigned i = 0; i < 16; ++i) {
        uintptr_t sample = (uintptr_t)r->jobs[i].samples;
        if (sample - (uintptr_t)out >= total) mask |= 1u << i;
    }
    iq8_trace_mask = mask;
}

static void iq8_trace_reply(const char *line) {
    const iq8_chain_result_t *r = &iq8_chain_result;
    size_t n = strlen(line);
    if ((n != 8 && n != 9) || line[6] != ' ' ||
        line[7] < '0' || line[7] > '9' ||
        (n == 9 && (line[7] != '1' || line[8] < '0' || line[8] > '5'))) {
        reply("ERR ITRACE ARG\n");
        return;
    }
    if (!(iq8_trace_mask & (1u << 16)) || !bench.consumed || bench.listening ||
        !r->jobs || r->jobs_count != 16) {
        reply("ERR ITRACE EMPTY\n");
        return;
    }
    unsigned index = n == 8 ? (unsigned)(line[7] - '0') : 10u + (unsigned)(line[8] - '0');
    const iq8_chain_job_t *job = r->jobs + index;
    const char *state = r->step > index + 9u ? "DONE" :
                        r->step == index + 9u ? "FAIL" : "SKIP";
    char frame[192], slack[16] = "NA";
    if (job->ready)
        snprintf(slack, sizeof(slack), "%d", (int)job->target - (int)job->ready);
    int size = snprintf(frame, sizeof(frame),
        "@ITRACE 1 %u %u %s %u %u %u %s %u %u %u %u\n",
        r->step, index, state, job->target, job->length, job->ready, slack,
        job->edge, job->bytes, (job->length + iq8_chain_tail_guard(r->tail_experiments)) * 2u,
        (unsigned)((iq8_trace_mask >> index) & 1u));
    reply(size > 0 && (size_t)size < sizeof(frame) ? frame : "ERR ITRACE SIZE\n");
}

"""

KEEP = """    else if (sent && bench.listening && exact_tail && jobs_count == 16 &&
             jobs != allocated_jobs && r->jobs == jobs && r->step) {
        iq8_trace_keep(out, total);
    }
"""


def apply(source, tree):
    """Extend only the balance overlay. No writes to iq8_chain_run or its callees."""
    probe = tree / "espsoup_iq8/iq8_probe.h"
    body = probe.read_text(encoding="utf-8")
    if "static DRAM_ATTR iq8_chain_job_t anchor_jobs[16];" not in body:
        raise ValueError("Tail trace requires the static balance job table")
    begin = body.index("static void iq8_chain_capture_plan(")
    end = body.index("static void iq8_chain_capture(", begin)
    code = _once(
        body[begin:end],
        "    if (send_bytes(line, strlen(line)) && valid)",
        "    bool sent = send_bytes(line, strlen(line));\n    if (sent && valid)",
    )
    code = _once(code, "bench_cleanup:", KEEP + "bench_cleanup:")
    probe.write_text(
        body[:begin] + TRACE + code + body[end:], encoding="utf-8", newline="\n"
    )
    receiver = source / "main/families/c5_c6_c61/receiver.c"
    check = '    if (bench.consumed && strcmp(line, "INFO")) {'
    changed = _once(
        receiver.read_text(encoding="utf-8"),
        check,
        '    if (!strncmp(line, "ITRACE", 6)) { iq8_trace_reply(line); return; }\n'
        + check,
    )
    receiver.write_text(changed, encoding="utf-8", newline="\n")


# In the reconstruction loop a raw word can equal the sentinel, or a packed
# pair can equal its lossy 16-bit projection. The second observation alone
# cannot establish sample loss. Keep only indices, never IQ or a DMA pointer.
FIRST = r"""
static struct {
    int index, window, job, offset;
} iq8_first;

static void iq8_first_note(unsigned index, unsigned window, int job, int offset) {
    if (!bench.listening || iq8_first.index >= 0) return;
    iq8_first.index = (int)index;
    iq8_first.window = (int)window;
    iq8_first.job = job;
    iq8_first.offset = offset;
}

static void iq8_first_reply(const char *line) {
    const iq8_chain_result_t *r = &iq8_chain_result;
    if (strcmp(line, "IFIRST")) {
        reply("ERR IFIRST ARG\n");
        return;
    }
    if (!(iq8_trace_mask & (1u << 16)) || !bench.consumed || bench.listening ||
        !r->jobs || r->jobs_count != 16 || !bench.round_id) {
        reply("ERR IFIRST EMPTY\n");
        return;
    }
    int index = iq8_first.index;
    int slot = index < 0 ? -1 : (int)((unsigned)index & (HALF_WORDS - 1));
    int k = iq8_first.job;
    const char *source = index < 0 ? "NONE" : k < 0 ? "RAW" : "PACKED";
    int used = -1, matches = -1, expected = -1;
    if (k >= 0) {
        // Static job counters survive cleanup. samples has already been freed.
        const iq8_chain_job_t *job = r->jobs + k;
        used = (int)job->used;
        matches = (int)job->missing;
        expected = (int)(job->length + iq8_chain_tail_guard(r->tail_experiments));
    }
    char frame[160];
    int size = snprintf(frame, sizeof(frame),
        "@IFIRST 1 %u %s %d %d %d %d %d %d %d %d\n",
        (unsigned)bench.round_id, source, index, iq8_first.window, slot, k,
        iq8_first.offset, used, matches, expected);
    reply(size > 0 && (size_t)size < sizeof(frame) ? frame : "ERR IFIRST SIZE\n");
}

"""

_RESET = """    iq8_first.index = iq8_first.window = iq8_first.job = iq8_first.offset = -1;
"""

# These are the three existing post-stop increments of r->missing. No new
# comparisons are needed and the original counters and decisions stay intact.
_MATCHES = (
    ("r->missing += raw == SENTINEL;", "1, -1, -1"),
    (
        "if (r->fast_tail) r->missing += out[i] == iq8_pack_word(SENTINEL);",
        "j, (int)k, (int)offset",
    ),
    ("r->missing += word == SENTINEL;", "j, -1, -1"),
)


def apply_first(source, tree):
    """Instrument only post-capture reconstruction in a staged priority2 tree."""
    from .iq_build_bench import PRIORITY_MARKER, PRIORITY_TAIL

    probe = tree / "espsoup_iq8/iq8_probe.h"
    receiver = source / "main/families/c5_c6_c61/receiver.c"
    body = probe.read_text(encoding="utf-8")
    code = receiver.read_text(encoding="utf-8")
    table = (
        "static const unsigned anchor_tail[] = {"
        + ", ".join(map(str, PRIORITY_TAIL))
        + "};"
    )
    if (
        PRIORITY_MARKER not in code
        or table not in code
        or TRACE not in body
        or KEEP not in body
        or "static DRAM_ATTR iq8_chain_job_t anchor_jobs[16];" not in body
        or FIRST_MARKER in body
        or "iq8_first_reply(line);" in code
    ):
        raise ValueError("IFIRST requires an unmodified priority2 trace overlay")
    begin = body.index(
        "    bool signature = false;",
        body.index("if (bench.listening) bench_result();"),
    )
    end = body.index("        valid = r->missing == 0;", begin)
    loop = body[begin:end]
    for match, args in _MATCHES:
        indent = loop[loop.rindex("\n", 0, loop.index(match)) + 1 : loop.index(match)]
        loop = _once(
            loop,
            match,
            "unsigned before_match = r->missing;\n"
            f"{indent}{match}\n"
            f"{indent}if (before_match != r->missing) iq8_first_note(i, {args});",
        )
    changed = _once(body[:begin], TRACE, TRACE + FIRST) + _RESET + loop + body[end:]
    handler = (
        '    if (!strncmp(line, "ITRACE", 6)) { iq8_trace_reply(line); return; }\n'
    )
    dispatch = _once(
        code,
        handler,
        handler
        + '    if (!strncmp(line, "IFIRST", 6)) { iq8_first_reply(line); return; }\n',
    )
    probe.write_text(changed, encoding="utf-8", newline="\n")
    receiver.write_text(dispatch, encoding="utf-8", newline="\n")
