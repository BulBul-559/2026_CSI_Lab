"""Opt-in C5 IQB1 batch build, stacked on the unchanged read-only LM1 stage."""

import hashlib
from pathlib import Path

from . import iq_build_retained_radio as radio
from .iq_overlay import ROOTS, _once

FLAG = "-DLAB_IQ_AIR_WINDOW=ON"
FILES = ("iq_air_window.h", "iq_air_window.c")
MARKERS = {
    "iq": ("CSI-LAB/IW/LEAF/1", "IHWINDOW "),
    "csi": ("CSI-LAB/IW/BRIDGE/1", "@IHWINDOW 1 ", "IHWINDOW "),
}

_CMAKE = """
if(NOT LAB_IQ_AIR_WINDOW OR NOT LAB_IQ_RETAINED_RADIO OR NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "Explicit dedicated C5 IQ window candidate required")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_AIR_WINDOW=1)
"""


def window_source(mode_dir, app):
    """Retain the previous LM1 envelope, challenge flow and PSA tag checks."""
    code = radio.radio_source(mode_dir, app)
    marker = MARKERS[app][0]
    code = _once(
        code,
        '#include "iq_link_group.h"',
        '#include "sdkconfig.h"\n#include "iq_link_group.h"\n#include "iq_air_window.h"\n'
        f'static const char iqw_id[] = "{marker}/" IQ_LINK_GROUP;',
    )
    code = _once(
        code,
        "    if (*(const volatile char *)iq_link_id",
        "    if (*(const volatile char *)iqw_id != 'C') return;\n    if (*(const volatile char *)iq_link_id",
    )
    code = _once(
        code,
        "static bool allowed(const char *p) {",
        """static bool allowed(const char *p) {
    if (!strncmp(p,"IHWINDOW ",9)) {
        iqw_request_t request;
        return iqw_parse(p,&request);
    }""",
    )
    if app == "csi":
        code = _once(
            code,
            "xQueueCreate(3,sizeof(incoming_t))",
            "xQueueCreate(IQW_SLOTS+2,sizeof(incoming_t))",
        )
        code = _once(
            code,
            "void mode_bench_bridge(const char *line,",
            """static void iqw_collect(const char *,const uint8_t [NONCE],char *,size_t);
void mode_bench_bridge(const char *line,""",
        )
        code = _once(
            code,
            "    if (!submitted || !wait_for('A',ticket,&reply)) {",
            """    if (submitted && !strncmp(line+34,"IHWINDOW ",9)) {
        iqw_collect(line+34,ticket,out,capacity);
        return;
    }
    if (!submitted || !wait_for('A',ticket,&reply)) {""",
        )
        return code + '\n#include "iq_air_window.c"\n'

    code = _once(
        code,
        "static bool submit(int peer,",
        """static bool iqw_start(void);
static bool iqw_stop(void);
static bool iqw_transmit(int,const packet_t *,int64_t);
static void iqw_stream(int,const packet_t *);
static bool submit(int peer,""",
    )
    code = _once(
        code,
        "esp_now_send(peer_mac(peer),(uint8_t*)&m,sizeof(m))==ESP_OK;",
        "iqw_transmit(peer,&m,esp_timer_get_time()+40000);",
    )
    code = _once(
        code,
        "    if (esp_now_register_recv_cb(receive_mode)!=ESP_OK) return;",
        "    if (!iqw_start() || esp_now_register_recv_cb(receive_mode)!=ESP_OK) return;",
    )
    return _once(
        code,
        "    char answer[BODY] = {0};",
        """    if (!strncmp(p->text,"IHWINDOW ",9)) {
        iqw_stream(sender,p);
        return;
    }
    char answer[BODY] = {0};""",
    )


def leaf_source(mode_dir):
    code = (mode_dir / "iq_retained_radio.c").read_text(encoding="utf-8")
    code = _once(code, '#include "lm_read.c"', '#include "iw_lm.c"')
    code = _once(
        code,
        "        if (esp_now_deinit() != ESP_OK) ok = false;",
        "        if (!iqw_stop()) ok = false;\n        if (esp_now_deinit() != ESP_OK) ok = false;",
    )
    return code + '\n#include "iq_air_window.c"\n'


def _bridge_main(text):
    return _once(
        text,
        "                        mode_bench_bridge(line,answer,sizeof(answer));\n                        emit(answer,strlen(answer));",
        """                        extern void iqw_emit_pending(void (*)(const void *,int));
                        mode_bench_bridge(line,answer,sizeof(answer));
                        emit(answer,strlen(answer));
                        iqw_emit_pending(emit);""",
    )


def _expected(mode_dir, app):
    contents = {name: (mode_dir / name).read_bytes() for name in FILES}
    contents["iw_lm.c"] = window_source(mode_dir, app).encode()
    if app == "iq":
        contents["iw_leaf.c"] = leaf_source(mode_dir).encode()
    return contents


def evidence(folder: Path, mode_dir: Path, app: str):
    """Verify the overlay source without exposing any private key header."""
    radio.evidence(folder, mode_dir, app)
    result = {}
    for name, expected in _expected(mode_dir, app).items():
        path = folder / name
        if path.is_symlink() or path.read_bytes() != expected:
            raise ValueError("Unexpected IQ window source: " + name)
        result[name] = hashlib.sha256(expected).hexdigest()
    return result


def apply(source: Path, tree: Path, mode_dir: Path, tmp: Path, app: str):
    """Apply after radio.apply in an isolated dual-slot staging tree."""
    del tmp
    main = source / "main"
    folder = main if app == "iq" else source / "firmware/dual"
    cmake = main / "CMakeLists.txt"
    modes = main / "modes.c"
    if (
        app not in MARKERS
        or source != (tree / ROOTS["c5"] if app == "iq" else tree)
        or folder.resolve() == mode_dir.resolve()
        or any(
            p.is_symlink() or not p.resolve().is_relative_to(tree.resolve())
            for p in (folder, cmake, modes)
        )
    ):
        raise ValueError("Expected a dedicated C5 LM1 staging tree")
    radio.evidence(folder, mode_dir, app)
    config = cmake.read_text(encoding="utf-8")
    if "LAB_IQ_RETAINED_RADIO=1" not in config:
        raise ValueError("Apply the retained-radio overlay first")
    contents = _expected(mode_dir, app)
    for name in contents:
        if (folder / name).exists() or (folder / name).is_symlink():
            raise FileExistsError("Do not overwrite previous IQ window staging")
    if app == "iq":
        config = _once(
            config, "SRCS iq_retained_radio.c lab_mode.c ", "SRCS iw_leaf.c lab_mode.c "
        )
    else:
        config = _once(
            config, '"../firmware/dual/lm_read.c"', '"../firmware/dual/iw_lm.c"'
        )
        modes.write_bytes(_bridge_main(modes.read_text(encoding="utf-8")).encode())
    for name, value in contents.items():
        (folder / name).write_bytes(value)
    cmake.write_bytes((config + _CMAKE).encode())
    evidence(folder, mode_dir, app)
