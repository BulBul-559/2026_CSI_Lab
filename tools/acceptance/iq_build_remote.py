"""Stage a dedicated, authenticated C5 A bridge or passive C5 B IQ leaf.

Keep all prior LM1/window sources as evidence. Only the derived translation
units below enter this candidate. The leaf publishes no UART or RF trigger
except the single authenticated WSNAP request.
"""

import hashlib
from pathlib import Path

from . import iq_build_air_window as window
from .iq_overlay import ROOTS, _once, _span

FLAG = "-DLAB_IQ_REMOTE=ON"
MARKERS = {
    "iq": ("CSI-LAB/REMOTE/LEAF/1", "@WSNAP 1 ", "@WSTAT 1 ", "@WFREE 1 "),
    "csi": ("CSI-LAB/REMOTE/BRIDGE/1", "WSNAP ", "WSTAT ", "WFREE "),
}

_CMAKE = """
if(NOT LAB_IQ_REMOTE OR NOT LAB_IQ_AIR_WINDOW OR NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "Explicit C5 remote staging required")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_REMOTE=1)
"""

_ALLOW = """
static bool allowed(const char *p) {
    if (mode_allowed(p)) return true;
    if (!strncmp(p,"IHWINDOW ",9)) {
        iqw_request_t request;
        return iqw_parse(p,&request);
    }
    size_t n=strlen(p);
    return n<=96 && strspn(p," ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdef")==n &&
           !strstr(p,"  ") && (!strncmp(p,"WSNAP ",6) || !strncmp(p,"WSTAT ",6) ||
                               !strncmp(p,"WFREE ",6));
}

"""


def _lm(mode_dir, app):
    code = window.window_source(mode_dir, app)
    original = (mode_dir / "mode_bench.c").read_text(encoding="utf-8")
    mode = original[
        original.index("static bool allowed(") : original.index("void mode_bench_poll(")
    ]
    code = _once(code, "CSI-LAB/IH/", "CSI-LAB/REMOTE/")
    code = _once(
        code,
        "if (radio.id>=3 || radio.id==LEAF) return;"
        if app == "csi"
        else "if (radio.id>=3) return;",
        "if (radio.id!=" + ("0" if app == "csi" else "LEAF") + ") return;",
    )
    code = _span(
        code,
        "static bool allowed(",
        "void mode_bench_poll(",
        _once(mode, "bool allowed(", "bool mode_allowed(") + _ALLOW,
    )
    if app == "iq":
        code = _once(
            code,
            "void mode_bench_poll(void) {",
            "static void iqr_dispatch(int,const packet_t *);\nvoid mode_bench_poll(void) {",
        )
        return _once(
            code,
            """    if (!strncmp(p->text,"IHWINDOW ",9)) {
        iqw_stream(sender,p);
        return;
    }
    char answer[BODY] = {0};
    link_answer(p->text, answer);
    if (answer[0]) submit(sender,'A',p->nonce,answer);""",
            "    iqr_dispatch(sender,p);",
        )
    guard = original[
        original.index("static void bridge_reservation(") : original.index(
            "void mode_bench_bridge("
        )
    ]
    code = _once(code, "void mode_bench_bridge(", guard + "void mode_bench_bridge(")
    code = _once(
        code,
        '        snprintf(out,capacity,"@WERR UNKNOWN',
        '        if (submitted) bridge_reservation(line+34,NULL);\n        snprintf(out,capacity,"@WERR UNKNOWN',
    )
    return _once(
        code,
        '    snprintf(out,capacity,"@WBR %s %s"',
        '    bridge_reservation(line+34,reply.text);\n    snprintf(out,capacity,"@WBR %s %s"',
    )


def _stream(mode_dir):
    code = (mode_dir / "iq_air_window.c").read_text(encoding="utf-8")
    # Only the remote leaf builds this file. The bridge still waits up to
    # 750 ms. Keep the original 500 ms window, with time for the final CRC,
    # authentication and a complete E callback, even when D runs long.
    code = _once(
        code,
        "static QueueHandle_t iqw_events;",
        """enum { IQR_SEND_US=120000, IQR_END_ROOM_US=IQR_SEND_US+25000 };
_Static_assert(IQR_SEND_US+IQR_END_ROOM_US<500000, "No IQ payload budget");
static QueueHandle_t iqw_events;""",
    )
    code = _once(
        code,
        "    if (iqw_stalled || !iqw_registered",
        """    bool data=packet->kind=='D', end=packet->kind=='E';
    if ((data || end) && !iqr_live()) return false;
    if (iqw_stalled || !iqw_registered""",
    )
    code = _once(
        code,
        "    if (deadline>now+40000) deadline=now+40000;",
        """    // R/A still must enter within the LM1 submission deadline.
    // For D/E never start a send if its callback budget would be clipped.
    if (data || end) {
        if (deadline>run.expires) deadline=run.expires;
        if (deadline-now<IQR_SEND_US+(data ? IQR_END_ROOM_US : 0)) return false;
    }
    deadline=now+IQR_SEND_US;""",
    )
    code = _once(
        code,
        """            if (xQueueReceive(iqw_events,&delivered,1))
                return delivered && esp_timer_get_time()<deadline && link_authorized(peer);""",
        """            if (xQueueReceive(iqw_events,&delivered,1)) {
                if (esp_timer_get_time()>=deadline) break;
                return delivered && link_authorized(peer);
            }""",
    )
    code = _once(
        code,
        "    int64_t deadline=esp_timer_get_time()+500000;",
        """    int64_t deadline=esp_timer_get_time()+500000;
    if (deadline>run.expires) deadline=run.expires;""",
    )
    code = _once(
        code,
        "        if (iqw_stalled || !link_authorized(peer) || esp_timer_get_time()>=deadline ||",
        """        if (deadline-esp_timer_get_time()<IQR_SEND_US+IQR_END_ROOM_US) break;
        if (iqw_stalled || !link_authorized(peer) ||""",
    )
    return _once(
        code,
        "        if (iqw_transmit(peer,&p,deadline)) confirmed|=bit;",
        """        if (iqw_transmit(peer,&p,deadline)) {
            confirmed|=bit;
            run.delivered[request.first/IQW_SLOTS]|=(uint16_t)bit;
        }""",
    )


def _leaf(mode_dir):
    code = window.leaf_source(mode_dir)
    code = _once(code, '#include "iq_retained_radio.h"', '#include "iq_remote.h"')
    code = _once(
        code,
        "static void link_answer(const char *line, char *out);",
        """static iqr_session_t run;
static bool iqr_live(void);""",
    )
    code = _once(code, '#include "iw_lm.c"', '#include "remote_lm.c"')
    code = _span(
        code,
        "bool iq_link_live(void) {",
        "static bool restore_sta(",
        """static bool link_authorized(int peer) {
    return radio.ready && radio.id==LEAF && peer==0;
}

""",
    )
    code = _span(code, "bool iq_link_command(", '#include "iq_air_window.c"', "")
    return _once(
        code,
        '#include "iq_air_window.c"',
        '#include "remote_window.c"\n#include "iq_remote.c"',
    )


def _receiver(code):
    code = _once(
        code,
        '#include "iq_rx_bench.h"',
        """static struct {
    bool consumed, listening;
    char boot[17];
    uint32_t round_id;
} bench;
static char remote_diag[448];""",
    )
    code = _once(code, '#include "iq_retained_radio.h"', '#include "iq_remote.h"')
    code = _span(
        code,
        "static uint32_t iq8_hold_update(",
        '#include "iq8_probe.h"',
        """static bool remote_drained(void) {
    return uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)) == ESP_OK;
}
""",
    )
    code = _once(
        code,
        "    lab_mode_init();",
        "    lab_mode_init();\n    iq_remote_init(&iq8_hold);",
    )
    code = _once(code, "iq_link_poll(&iq8_hold);", "iq_remote_poll();")
    code = _once(code, "iq_link_polling()", "iq_remote_online()")
    code = _once(
        code,
        "        if (lab_mode_command(line, !held,",
        """        if (held && *line=='M' && strcmp(line,"MINFO")) {
            reply("@ERR BUSY\\n");
            continue;
        }
        if (lab_mode_command(line, !held,""",
    )
    code = _span(
        code,
        "        if (iq_link_command(",
        "        if (iq_retained_command(",
        """        if (iq_remote_uart(line, send_bytes, remote_drained, reply)) continue;
""",
    )
    plan = code[
        code.index("        static const unsigned anchor_tail[]") : code.index(
            "        bench_wipe(bench.tag,",
            code.index("        static const unsigned anchor_tail[]"),
        )
    ]
    if "8640, 179456, 1797, 7552, anchor_tail);" not in plan:
        raise ValueError("Expected the 179456-pair priority2 plan")
    return (
        code[: code.index("static unsigned listen_mhz(")]
        + """
void iq_remote_capture(const char *boot,uint32_t round) {
    if (bench.consumed || iq_retained_busy(&iq8_hold) || lab_mode_reserved()) return;
    bench.consumed=true;
    memcpy(bench.boot,boot,17);
    bench.round_id=round;
    frequency_mhz=2462;
    rx_ready=false;
"""
        + plan
        + r"""}

static void handle_command(char *line) {
    if (!strncmp(line, "ITRACE", 6)) { iq8_trace_reply(line); return; }
    if (!strncmp(line, "IFIRST", 6)) { iq8_first_reply(line); return; }
    if (!strcmp(line,"IDIAG") && remote_diag[0]) { reply(remote_diag); return; }
    if (!strcmp(line, "INFO")) {
        char text[64];
        snprintf(text,sizeof(text),BURST_ID " 6 burst %u\n", IQ_WORDS);
        reply(text);
        return;
    }
    reply("ERR command\n");
}
"""
    )


def _probe(code):
    code = _span(
        code,
        "        if (bench.listening && !bench_take())",
        "        iq8_run_on_rtc_stack(",
        """        prepare_rx();
        vTaskDelay(pdMS_TO_TICKS(10));
        dump_arm(2, 0x1ffffu, false, &iq8_reverse_state.owner);
""",
    )
    code = _once(code, "        if (bench.listening) bench_result();", "")
    code = _span(
        code,
        "    if (bench.listening && status && !bench.callback_us)",
        "    if (bs) bitscrambler_free(bs);",
        """    if (bench.listening && status) goto bench_cleanup;
""",
    )
    return _span(
        code,
        "    bool sent = send_bytes(line, strlen(line));\n    bool wire_ok = sent;",
        "bench_cleanup:",
        """    snprintf(remote_diag,sizeof(remote_diag),"%s",line);
    if (bench.listening && exact_tail && jobs_count == 16) {
        if (valid && signature && !status && count == 179456 && r->step == 25 && !r->missing) {
            if (iq_retained_take(&iq8_hold,bench.boot,bench.round_id,out,
                                 count*2u,snapshot_crc,true,false)) out=NULL;
        } else if (jobs != allocated_jobs && r->jobs == jobs && r->step) {
            iq8_trace_keep(out, total);
        }
    }
""",
    )


def _expected(mode_dir, app):
    files = {
        "iq_remote.h": (mode_dir / "iq_remote.h").read_bytes(),
        "remote_lm.c": _lm(mode_dir, app).encode(),
    }
    if app == "iq":
        files.update(
            {
                "mode_bench.c": (mode_dir / "mode_bench.c").read_bytes(),
                "iq_remote.c": (mode_dir / "iq_remote.c").read_bytes(),
                "remote_window.c": _stream(mode_dir).encode(),
                "remote_leaf.c": _leaf(mode_dir).encode(),
            }
        )
    return files


def evidence(folder: Path, mode_dir: Path, app: str):
    window.evidence(folder, mode_dir, app)
    result = {}
    for name, expected in _expected(mode_dir, app).items():
        path = folder / name
        if path.is_symlink() or path.read_bytes() != expected:
            raise ValueError("Unexpected remote source: " + name)
        result[name] = hashlib.sha256(expected).hexdigest()
    return result


def apply(source: Path, tree: Path, mode_dir: Path, tmp: Path, app: str):
    del tmp
    main = source / "main"
    folder = main if app == "iq" else source / "firmware/dual"
    cmake = main / "CMakeLists.txt"
    receiver = main / "families/c5_c6_c61/receiver.c"
    probe = tree / "espsoup_iq8/iq8_probe.h"
    if (
        app not in MARKERS
        or source != (tree / ROOTS["c5"] if app == "iq" else tree)
        or folder.resolve() == mode_dir.resolve()
        or any(
            p.is_symlink() or not p.resolve().is_relative_to(tree.resolve())
            for p in (folder, cmake, receiver, probe)
        )
    ):
        raise ValueError("Expected an isolated C5 staging directory")
    window.evidence(folder, mode_dir, app)
    config = cmake.read_text(encoding="utf-8")
    if "LAB_IQ_AIR_WINDOW=1" not in config:
        raise ValueError("Apply the window overlay first")
    files = _expected(mode_dir, app)
    for name in files:
        if (folder / name).exists() or (folder / name).is_symlink():
            raise FileExistsError("Do not overwrite existing remote staging")
    if app == "iq":
        config = _once(
            config, "SRCS iw_leaf.c lab_mode.c ", "SRCS remote_leaf.c lab_mode.c "
        )
        rx = _receiver(receiver.read_text(encoding="utf-8"))
        iq8 = _probe(probe.read_text(encoding="utf-8"))
        receiver.write_bytes(rx.encode())
        probe.write_bytes(iq8.encode())
    else:
        config = _once(
            config, '"../firmware/dual/iw_lm.c"', '"../firmware/dual/remote_lm.c"'
        )
    for name, value in files.items():
        (folder / name).write_bytes(value)
    cmake.write_bytes((config + _CMAKE).encode())
    evidence(folder, mode_dir, app)
