"""One-shot CH11 lab variant. Only called on a new, isolated C5 build tree."""

import shutil

from .iq_overlay import _once

FILES = {
    "iq": ("iq_rx_bench.h", "iq_tx_wire.h"),
    "csi": ("iq_tx.c", "iq_tx.h", "iq_tx_wire.h"),
}
MARKERS = {
    "iq": ("IARMED ", "@ANCHOR ", "CSI_REQUIRED", "ERR IARM TIMEOUT"),
    "csi": ("@ISTAT ", "@IPREP "),
}
# Older TX images can still be audited. Detect each extension in the linked
# application independently of the source revision used for inspection.
NO_ANNOUNCE = "CSI-LAB/SYNC/NO-ANNOUNCE/1"
OPTIONAL_TX_MARKERS = ("@IREADY ", "@IPREPC ", "@ILAT ", NO_ANNOUNCE)


def apply_iram_drain(tree):
    """Keep the DMA handoff off flash without changing thresholds or timing."""
    path = tree / "espsoup_iq8/iq8_chain.h"
    original = path.read_text(encoding="utf-8")
    patched = _once(
        original,
        "static IQ8_CAPTURE_HOT bool iq8_chain_drain(",
        "static IRAM_ATTR __attribute__((noinline)) bool iq8_chain_drain(",
    )
    path.write_text(patched, encoding="utf-8", newline="\n")


def apply_short_ninth(source):
    """Only shorten the ninth IARM window. Leave direct capture unchanged."""
    path = source / "main/families/c5_c6_c61/receiver.c"
    original = path.read_text(encoding="utf-8")
    start = original.index("        bench.listening = true;")
    end = original.index("        bench.listening = false;", start)
    body = _once(
        original[start:end],
        "8576, 179456, 1797, 7424, NULL);",
        "8320, 179456, 1797, 7424, NULL);",
    )
    path.write_text(
        original[:start] + body + original[end:], encoding="utf-8", newline="\n"
    )


ANCHOR_TAIL = (
    7424,
    6656,
    5952,
    5440,
    4864,
    4352,
    3840,
    3392,
    2944,
    2432,
    2048,
    1728,
    1408,
    1088,
    768,
    384,
)


GUARD_TAIL = (
    7488,
    6720,
    6016,
    5376,
    4800,
    4288,
    3776,
    3328,
    2880,
    2432,
    2048,
    1728,
    1408,
    1088,
    768,
    448,
)


BALANCE_TAIL = (
    7552,
    6784,
    6080,
    5440,
    4864,
    4288,
    3776,
    3264,
    2880,
    2368,
    1984,
    1664,
    1344,
    1024,
    704,
    384,
)
# This is a separate acquisition contract. The receiver stops at its declared
# final counter, never selecting a prefix of an unsuccessful longer capture.
SHORT_PAIRS = 163840
SHORT_TAIL = BALANCE_TAIL[:7]
SHORT_MARKER = "CSI-LAB/IARM/163840/8640/7"
# Stage only late even jobs. Give the following odd PSRAM jobs more time.
# Keep the first 16-job run inspectable. It reached job 14 with -31 pairs.
FIRST_PRIORITY_TAIL = BALANCE_TAIL[:8] + (3008, 2368, 2048, 1536, 1344, 960, 768, 320)
PRIORITY_TAIL = BALANCE_TAIL[:8] + (3072, 2368, 2048, 1600, 1408, 960, 640, 256)
PRIORITY_MARKER = "CSI-LAB/IARM/179456/8640/PRIORITY"
TAIL_PLANS = {
    True: (8320, ANCHOR_TAIL),
    "guard": (8448, GUARD_TAIL),
    "balance": (8640, BALANCE_TAIL),
    "short": (8640, SHORT_TAIL),
    "priority": (8640, PRIORITY_TAIL),
}


def apply_tail_plan(source, tree, *, plan=True):
    """Fix the exact IARM duration and all DMA jobs before the radio starts."""
    ninth, tail = TAIL_PLANS[plan]
    pairs = SHORT_PAIRS if plan == "short" else 179456
    if (
        len(tail) != (7 if plan == "short" else 16)
        or 116416 + ninth + sum(tail) != pairs
        or any(n <= 0 or n % 64 for n in tail)
    ):
        raise ValueError("Invalid anchor tail")
    apply_short_ninth(source)
    path = source / "main/families/c5_c6_c61/receiver.c"
    body = path.read_text(encoding="utf-8")
    body = _once(
        body,
        "        bench.listening = true;",
        "        static const unsigned anchor_tail[] = {"
        + ", ".join(str(n) for n in tail)
        + "};\n        bench.listening = true;",
    )
    body = _once(
        body,
        "8320, 179456, 1797, 7424, NULL);",
        f"{ninth}, {pairs}, 1797, {tail[0]}, anchor_tail);",
    )
    if plan in ("short", "priority"):
        marker = SHORT_MARKER if plan == "short" else PRIORITY_MARKER
        body = _once(
            body,
            "        static const unsigned anchor_tail[] = {",
            f'        static const char anchor_profile[] __attribute__((used, retain)) = "{marker}";\n'
            "        static const unsigned anchor_tail[] = {",
        )
    path.write_text(body, encoding="utf-8", newline="\n")
    for name, fn in (
        ("iq8_reverse.h", "unsigned iq8_reverse_mount("),
        ("iq8_chain.h", "bool iq8_chain_prepare_dma("),
    ):
        path = tree / "espsoup_iq8" / name
        changed = _once(
            path.read_text(encoding="utf-8"),
            "static IQ8_CAPTURE_HOT " + fn,
            "static IRAM_ATTR __attribute__((noinline)) " + fn,
        )
        path.write_text(changed, encoding="utf-8", newline="\n")
    if plan in ("guard", "balance", "short", "priority"):
        path = tree / "espsoup_iq8/iq8_chain.h"
        changed = path.read_text(encoding="utf-8")
        for decl, fn in (
            ("static ", "unsigned iq8_chain_mount_rx("),
            ("static IQ8_CAPTURE_HOT ", "unsigned iq8_chain_mount_span("),
            ("static IQ8_CAPTURE_HOT ", "void iq8_chain_run("),
        ):
            changed = _once(
                changed, decl + fn, "static IRAM_ATTR __attribute__((noinline)) " + fn
            )
        path.write_text(changed, encoding="utf-8", newline="\n")
    if plan in ("balance", "short", "priority"):
        # Keep the regular allocation and its cleanup. Metadata alone moves
        # out of PSRAM to avoid contention with the spill during a handoff.
        path = tree / "espsoup_iq8/iq8_probe.h"
        changed = _once(
            path.read_text(encoding="utf-8"),
            "    iq8_chain_job_t *allocated_jobs = jobs;",
            f"""    iq8_chain_job_t *allocated_jobs = jobs;
    if (exact_tail && jobs_count == {len(tail)}) {{
        static DRAM_ATTR iq8_chain_job_t anchor_jobs[{len(tail)}];
        memcpy(anchor_jobs, jobs, sizeof(anchor_jobs));
        jobs = anchor_jobs;
    }}""",
        )
        if plan == "priority":
            changed = _once(
                changed,
                "        for (unsigned i = iq8_chain_result.first_stage ? 2 : 0; i < jobs_count; i += 2) {",
                """        const bool late_sram = bench.listening && exact_tail && jobs_count == 16;
        unsigned stage_begin = late_sram ? 8u : (iq8_chain_result.first_stage ? 2u : 0u);
        for (unsigned i = stage_begin; i < jobs_count; i += 2) {""",
            )
            changed = _once(
                changed,
                "        if (!staged_jobs) status = ESP_ERR_NO_MEM;",
                """        if (!staged_jobs || (late_sram && staged_jobs != 4))
            status = ESP_ERR_NO_MEM;""",
            )
        path.write_text(changed, encoding="utf-8", newline="\n")


def apply_split_sixth(tree):
    """Start validating the sixth spill earlier without changing its samples."""
    path = tree / "espsoup_iq8/iq8_chain.h"
    original = path.read_text(encoding="utf-8")
    patched = _once(
        original,
        "        unsigned tx_nodes = iq8_reverse_mount(IQ8_CHAIN_FOURTH_TX, DUMP_BUF + slot, words * 4, true);",
        """        // The authorized 8640-pair spill uses 256 + 8*1008 + 320.
        // Keep all samples, final EOF, alignment and the full signature pass.
        enum { IQ8_HANDOFF_HEAD = 256 };
        _Static_assert(1 + (IQ8_CHAIN_NINTH_MAX + 64 - IQ8_HANDOFF_HEAD + 1007) / 1008
                       <= IQ8_CHAIN_FOURTH_TX_SLOTS, "Sixth spill list too long");
        if (words != 8640u || slot + words > HALF_WORDS) goto stop;
        iq8_dma_desc_t *head = IQ8_CHAIN_FOURTH_TX;
        unsigned tx_nodes = 1 + iq8_reverse_mount(head + 1, DUMP_BUF + slot + IQ8_HANDOFF_HEAD,
                                                (words - IQ8_HANDOFF_HEAD) * 4, true);
        head->control = (1u << 31) | ((4u * IQ8_HANDOFF_HEAD) << 12) | (4u * IQ8_HANDOFF_HEAD);
        head->buffer = (uint8_t *)(DUMP_BUF + slot);
        head->next = head + 1;""",
    )
    path.write_text(patched, encoding="utf-8", newline="\n")


_ARM = r"""    if (!strncmp(line, "IARM", 4)) {
        size_t n = strlen(line);
        bool ok = !bench.consumed && !rx_ready && bench_parse(line);
        bench_wipe(line, n);
        if (!ok) {
            bench_wipe(bench.tag, sizeof(bench.tag));
            reply(bench.consumed ? "ERR IARM CSI_REQUIRED\n" : "ERR IARM ARG\n");
            return;
        }
        // A timeout or partial failure consumes this boot's authorization.
        bench.consumed = true;
        bench.listening = true;
        iq8_dma_profile = 3;
        iq8_chain_capture_plan(IQ8_CHAIN_SEVENTH_FIFTH, IQ8_CHAIN_SEVENTH_SIXTH,
                               IQ8_CHAIN_SEVENTH_MAX, IQ8_CHAIN_NINTH_EIGHTH,
                               8576, 179456, 1797, 7424, NULL);
        iq8_dma_profile = 0;
        bench.listening = false;
        bench_wipe(bench.tag, sizeof(bench.tag));
        return;
    }
    if (bench.consumed && strcmp(line, "INFO")) {
        reply("ERR IARM CSI_REQUIRED\n");
        return;
    }
    if (!rx_ready && (listen_mhz(line) ||
                      !strcmp(line, "IQ8CHAINLONG 179456 1797 8576 7424"))) {
        // A direct manual capture also precludes subsequent anchor reception.
        if (esp_wifi_set_mode(WIFI_MODE_NULL) != ESP_OK ||
            esp_wifi_set_promiscuous(true) != ESP_OK) {
            bench.consumed = true;
            reply("ERR IARM HANDOFF\n");
            return;
        }
        prepare_rx();
    }
"""


def receiver(text):
    text = _once(
        text,
        '#include "iq8_probe.h"',
        '#include "iq_rx_bench.h"\n#include "iq8_probe.h"',
    )
    text = _once(
        text, "esp_wifi_set_mode(WIFI_MODE_NULL)", "esp_wifi_set_mode(WIFI_MODE_STA)"
    )
    text = _once(
        text,
        """    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_channel(1,WIFI_SECOND_CHAN_NONE));
    prepare_rx();""",
        "    ESP_ERROR_CHECK(esp_wifi_set_channel(11,WIFI_SECOND_CHAN_NONE));",
    )
    return _once(
        text,
        "    unsigned mhz = listen_mhz(line);",
        _ARM + "    unsigned mhz = listen_mhz(line);",
    )


def chain(text):
    # No waits or callbacks in the IRQ-masked RTC routine. Keep exact capture
    # parameters, diagnostics, output bytes, validation and cleanup intact.
    start = text.index("static void iq8_chain_capture_plan(")
    end = text.index("static void iq8_chain_capture(", start)
    body = text[start:end]
    body = _once(
        body,
        "        prepare_rx();",
        """        if (bench.listening && !bench_take()) goto bench_cleanup;
        prepare_rx();
        if (bench.listening && !bench_wait()) {
            reply("ERR IARM MISSED\\n");
            goto bench_cleanup;
        }""",
    )
    body = _once(
        body,
        "        iq8_run_on_rtc_stack(",
        """        if (bench.listening && !bench_gate()) {
            dump_halt(iq8_reverse_state.owner);
            reply("ERR IARM MISSED\\n");
            goto bench_cleanup;
        }
        iq8_run_on_rtc_stack(""",
    )
    body = _once(
        body,
        "        status = esp_cache_msync(out, total, ESP_CACHE_MSYNC_FLAG_DIR_M2C);",
        """        if (bench.listening) bench_result();
        status = esp_cache_msync(out, total, ESP_CACHE_MSYNC_FLAG_DIR_M2C);""",
    )
    body = _once(
        body,
        "    if (bs) bitscrambler_free(bs);",
        """    if (bench.listening && status && !bench.callback_us) {
        reply("ERR IARM PREPARE\\n");
        goto bench_cleanup;
    }
    if (bs) bitscrambler_free(bs);
    bs = NULL;""",
    )
    body = _once(
        body,
        "    free(out);",
        """bench_cleanup:
    if (bs) bitscrambler_free(bs);
    free(out);""",
    )
    return text[:start] + body + text[end:]


def apply(source, tree, mode, app):
    folder = source / ("main" if app == "iq" else "firmware/dual")
    for name in FILES[app]:
        shutil.copyfile(mode / name, folder / name)
    if app == "iq":
        for path, transform in (
            (folder / "families/c5_c6_c61/receiver.c", receiver),
            (tree / "espsoup_iq8/iq8_probe.h", chain),
        ):
            path.write_text(
                transform(path.read_text(encoding="utf-8")),
                encoding="utf-8",
                newline="\n",
            )
        with (folder / "CMakeLists.txt").open(
            "a", encoding="utf-8", newline="\n"
        ) as fp:
            fp.write("""
if(NOT LAB_IQ_SYNC_BENCH OR NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "C5 IQ bench requires explicit opt-in")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_SYNC_BENCH=1)
""")
