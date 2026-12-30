"""Opt-in S31 Ethernet bench, applied only to an extracted dual IQ candidate."""

from pathlib import Path

from .iq_overlay import ROOTS, _once

PROJECT = Path(__file__).resolve().parents[2]
MODULES = ("s31_stream.c", "s31_stream.h", "s31_pump.inc")


def _phy():
    """Reuse just this board's existing PHY wiring and delay configuration."""
    source = (PROJECT / "main/ether.h").read_text(encoding="utf-8")
    start = source.index("    eth_mac_config_t mc = ETH_MAC_DEFAULT_CONFIG();")
    end = source.index("    esp_netif_config_t nc=", start)
    phy = source[start:end]
    if any(s in phy for s in ("#include", "CSI_ETH_KEY", "socket(", "netif", "udp")):
        raise ValueError("Unexpected commands in Ethernet PHY configuration")
    return phy.encode("utf-8")


def apply_stream_overlay(tree: Path):
    main = tree / ROOTS["s31"] / "main"
    if (
        not (tree / "manifest.json").is_file()
        or not (main / "lab_mode.c").is_file()
        or not main.resolve().is_relative_to(tree.resolve())
    ):
        raise ValueError("Requires an extracted dual application")
    extra = {
        main / name: (PROJECT / "firmware/iq_stream" / name).read_bytes()
        for name in MODULES
    }
    extra[main / "s31_phy.inc"] = _phy()
    if any(p.exists() or p.is_symlink() for p in extra):
        raise FileExistsError("Stream overlay already installed")
    cmake = main / "CMakeLists.txt"
    receiver = main / "snapshot.c"
    if cmake.is_symlink() or receiver.is_symlink():
        raise ValueError("Refusing redirected source paths")
    cm = _once(
        cmake.read_text(encoding="utf-8"),
        "SRCS lab_mode.c snapshot.c",
        "SRCS lab_mode.c snapshot.c s31_stream.c",
    )
    cm = _once(cm, "PRIV_REQUIRES app_update", "PRIV_REQUIRES esp_eth app_update")
    c = _once(
        receiver.read_text(encoding="utf-8"),
        '#include "lab_mode.h"',
        '#include "lab_mode.h"\n#include "s31_stream.h"',
    )
    c = _once(
        c,
        "    while (remaining) {",
        """    while (remaining) {
        if (!out && (failure = st_poll()) != NULL) break;""",
    )
    c = _once(
        c,
        "        memcpy(out, events[slot].data, length);",
        """        if (out) memcpy(out, events[slot].data, length);
        else if ((failure = st_stage(events[slot].data, length)) != NULL) break;""",
    )
    c = _once(
        c,
        "        out += length;",
        """        if (out) out += length;
        else st_publish();""",
    )
    c = _once(
        c,
        "static void command_loop(void *arg) {",
        '#include "s31_pump.inc"\n\nstatic void command_loop(void *arg) {',
    )
    anchor = "        size_t max_pairs = heap_caps_get_largest_free_block("
    c = _once(
        c,
        anchor,
        "        if (stream_command(line, response, sizeof(response))) continue;\n"
        + anchor,
    )
    if c.index("if (lab_mode_command(") > c.index("if (stream_command("):
        raise ValueError("Mode reservation gate must precede stream commands")
    for target, data in extra.items():
        target.write_bytes(data)
    receiver.write_text(c, encoding="utf-8", newline="\n")
    cmake.write_text(cm, encoding="utf-8", newline="\n")
