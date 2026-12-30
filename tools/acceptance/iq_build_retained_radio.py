"""Private post-ADC LM1 experiment over a retained C5 or a mode-only bridge."""

import hashlib
import shutil
from pathlib import Path

from .iq_build_mode import _authority
from .iq_overlay import ROOTS, _once, _span

FLAG = "-DLAB_IQ_RETAINED_RADIO=ON"
FILES = ("iq_retained_radio.h", "iq_retained_radio.c")
MARKERS = {
    "iq": ("CSI-LAB/IH/LEAF/1", "@IHLINK 1 ", "@IHOFF 1 ", "@IHPART 1 "),
    "csi": ("CSI-LAB/IH/BRIDGE/1", "IHPART ", "IHCHECK ", "IHOLD "),
}

_ALLOW = r"""static bool allowed(const char *p) {
    size_t n = strlen(p);
    return n <= 96 && strspn(p," ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdef") == n &&
           !strstr(p, "  ") && (!strncmp(p,"IHOLD ",6) || !strncmp(p,"IHCHECK ",8) ||
                                !strncmp(p,"IHPART ",7));
}

"""

_CMAKE = """
if(NOT LAB_IQ_RETAINED_RADIO OR NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "Explicit C5 retained radio staging required")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_RETAINED_RADIO=1)
"""


def radio_source(mode_dir: Path, app: str) -> str:
    """Keep the original LM1 MAC/HMAC, challenge and encrypted peer setup."""
    marker = MARKERS[app][0]
    text = (mode_dir / "mode_bench.c").read_text(encoding="utf-8")
    text = _span(
        text,
        "// Closed lab maintenance variant.",
        '#include "mode_bench.h"',
        '#ifndef LAB_IQ_RETAINED_RADIO\n#error "Isolated LM1 readout only"\n#endif\n'
        '#include "iq_link_group.h"\n'
        f'static const char iq_link_id[] = "{marker}/" IQ_LINK_GROUP;\n',
    )
    text = _once(
        text,
        "void mode_bench_init(void) {",
        """void mode_bench_init(void) {
    if (*(const volatile char *)iq_link_id != 'C') return;""",
    )
    text = _span(text, "static bool allowed(", "void mode_bench_poll(", _ALLOW)
    if app == "csi":
        text = _once(text, "if (radio.id>=3)", "if (radio.id>=3 || radio.id==LEAF)")
        text = _span(
            text,
            "void mode_bench_poll(",
            "static bool wait_for(",
            "void mode_bench_poll(void) {}\n\n",
        )
        text = _span(
            text, "static void bridge_reservation(", "void mode_bench_bridge(", ""
        )
        text = _once(
            text, "        if (submitted) bridge_reservation(line+34,NULL);\n", ""
        )
        return _once(text, "    bridge_reservation(line+34,reply.text);\n", "")

    # Leaf has no bridge, generic slot dispatcher, or method to run an ADC
    # command over LM1. Only the peer selected on the UART is provisioned.
    text = (
        text[: text.index("    char answer[256];")]
        + """    char answer[BODY] = {0};
    link_answer(p->text, answer);
    if (answer[0]) submit(sender,'A',p->nonce,answer);
}
"""
    )
    text = _once(
        text,
        "    if (status!=PSA_SUCCESS) return;",
        "    if (status!=PSA_SUCCESS) return;\n    link_state.imported=true;",
    )
    text = _span(
        text,
        "#ifdef LAB_CSI_IMAGE",
        "    for (int i=0;i<3;++i) {\n        if (i==LEAF)",
        """    if (radio.id!=LEAF || esp_now_init()!=ESP_OK) return;
    link_state.initialized=true;
    if (esp_now_set_pmk(pmk)!=ESP_OK) return;
""",
    )
    text = _once(text, "if (i==LEAF) continue;", "if (i!=link_state.peer) continue;")
    text = _once(
        text,
        "#endif\n    if (esp_now_register_recv_cb",
        "    if (esp_now_register_recv_cb",
    )
    text = _once(
        text,
        "    if (!auth(p,sender,false)",
        "    if (!link_authorized(sender) || !auth(p,sender,false)",
    )
    text = _once(
        text,
        "    if (p->kind=='Q'",
        """    size_t end=strlen(p->text)+1;
    for (;end<BODY;++end) if (p->text[end]) return;
    if (p->kind=='Q'""",
    )
    return _once(
        text,
        "return auth(&m,peer,true) &&",
        "return auth(&m,peer,true) && link_authorized(peer) &&",
    )


def _receiver(text):
    text = _once(
        text,
        '#include "iq_retained.h"',
        '#include "iq_retained.h"\n#include "iq_retained_radio.h"',
    )
    text = _once(
        text,
        "        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1) continue;",
        """        iq_link_poll(&iq8_hold);
        if (uart_read_bytes(UART_NUM_0, &ch, 1, iq_link_polling() ? 1 : portMAX_DELAY) != 1) continue;""",
    )
    return _once(
        text,
        "        if (iq_retained_get(&iq8_hold,",
        """        if (iq_link_command(&iq8_hold, line, reply)) continue;
        if (iq_retained_get(&iq8_hold,""",
    )


def _peers(mode_dir):
    text = (mode_dir.parents[1] / "main/modes.c").read_text(encoding="utf-8")
    peers = [
        line
        for line in text.splitlines()
        if line.startswith(
            ("static const uint8_t macs[][6]=", "static const uint8_t external0[6]=")
        )
    ]
    if len(peers) != 2:
        raise ValueError("Expected registered CSI peers")
    return "#include <stdint.h>\n" + "\n".join(peers) + "\n"


def _group(folder):
    group = (folder / "mode_group.id").read_text(encoding="ascii")
    if len(group) != 32 or set(group) - set("0123456789abcdef"):
        raise ValueError("Invalid LM1 group")
    return f'#define IQ_LINK_GROUP "{group}"\n'


def evidence(folder: Path, mode_dir: Path, app: str):
    expected = {
        "lm_read.c": radio_source(mode_dir, app).encode(),
        "iq_link_group.h": _group(folder).encode(),
        "mode_peers.h": _peers(mode_dir).encode(),
        "mode_bench.h": (mode_dir / "mode_bench.h").read_bytes(),
    }
    if app == "iq":
        expected.update({name: (mode_dir / name).read_bytes() for name in FILES})
    else:
        expected["mode_bench.c"] = (mode_dir / "mode_bench.c").read_bytes()
    for name, value in expected.items():
        path = folder / name
        if path.is_symlink() or path.read_bytes().replace(
            b"\r\n", b"\n"
        ) != value.replace(b"\r\n", b"\n"):
            raise ValueError("Invalid retained radio source: " + name)
    return {
        name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
        for name in expected
    }


def apply(source: Path, tree: Path, mode_dir: Path, tmp: Path, app: str):
    """Apply only to a new dedicated tree. Never modify the legacy transports."""
    main = source / "main"
    folder = main if app == "iq" else source / "firmware/dual"
    cmake = main / "CMakeLists.txt"
    iq = app == "iq"
    receiver = main / "families/c5_c6_c61/receiver.c"
    if (
        app not in MARKERS
        or source != (tree / ROOTS["c5"] if iq else tree)
        or folder.resolve() == mode_dir.resolve()
        or not (folder / "lab_mode.c").is_file()
        or (folder / "lm_read.c").exists()
        or (
            iq
            and (
                not (tree / "manifest.json").is_file()
                or not (main / "iq_retained.h").is_file()
            )
        )
        or any(
            p.is_symlink() or not p.resolve().is_relative_to(tree.resolve())
            for p in (cmake, folder, receiver if iq else main / "modes.c")
        )
    ):
        raise ValueError("Expected a fresh isolated C5 receiver or mode-only bridge")
    if iq and any(
        (folder / name).exists()
        for name in (
            *FILES,
            "mode_auth.h",
            "mode_group.id",
            "mode_peers.h",
            "lab_keys.h",
            "mode_bench.h",
            "mode_bench.c",
        )
    ):
        raise ValueError("Unexpected pre-existing IQ link files")
    for name in (
        "lm_read.c",
        "iq_link_group.h",
        "mode_group.id",
        "mode_auth.h",
        "mode_peers.h",
        "lab_keys.h",
        "mode_bench.h",
        *FILES,
    ):
        if (folder / name).is_symlink():
            raise ValueError("Redirected staging file")
    code = radio_source(mode_dir, app)
    config = cmake.read_text(encoding="utf-8")
    if iq:
        updated = _receiver(receiver.read_text(encoding="utf-8"))
        config = _once(
            config,
            "idf_component_register(SRCS lab_mode.c ",
            "idf_component_register(SRCS iq_retained_radio.c lab_mode.c ",
        )
        config = _once(
            config, "REQUIRES ${dependencies}", "REQUIRES ${dependencies} mbedtls"
        )
        peers = _peers(mode_dir)
        _authority(tmp, folder)
        for name in (*FILES, "mode_bench.h"):
            shutil.copyfile(mode_dir / name, folder / name)
        shutil.copyfile(mode_dir.parents[1] / "main/lab_keys.h", folder / "lab_keys.h")
        (folder / "mode_peers.h").write_bytes(peers.encode())
        receiver.write_bytes(updated.encode())
    else:
        config = _once(
            config, '"../firmware/dual/mode_bench.c"', '"../firmware/dual/lm_read.c"'
        )
    (folder / "iq_link_group.h").write_bytes(_group(folder).encode())
    (folder / "lm_read.c").write_bytes(code.encode())
    cmake.write_bytes((config + _CMAKE).encode())
    evidence(folder, mode_dir, app)
