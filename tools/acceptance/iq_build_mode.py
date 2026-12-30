"""Strictly isolated over-the-air slot maintenance lab. No ADC or CSI."""

import secrets
import shutil

from .iq_overlay import _once

MODULES = ("mode_bench.h", "mode_bench.c")
MARKERS = {"csi": ("@WBR ", "@WERR ", "ERR MODE_ONLY"), "iq": ("ERR MODE_ONLY",)}


def _authority(tmp, folder):
    # Shared only by the local bench build set. Never print or package.
    private = tmp / "iq-dual-mode-private"
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret = private / "authority.bin"
    if private.is_symlink() or secret.is_symlink():
        raise ValueError("Redirected bench key path")
    if not secret.exists():
        with secret.open("xb") as fp:
            fp.write(secrets.token_bytes(48))
    data = secret.read_bytes()
    if len(data) != 48:
        raise ValueError("Incomplete lab authority")
    (folder / "mode_group.id").write_text(data[32:].hex(), encoding="ascii")
    (folder / "mode_auth.h").write_text(
        "#pragma once\n#include <stdint.h>\nstatic const uint8_t mode_authority[32]={"
        + ",".join(str(byte) for byte in data[:32])
        + "};\n",
        encoding="ascii",
    )


def _csi(text):
    # No idle heartbeats, acquisition traffic, UDP or generic wireless commands
    # while the management variant is active. Leave UART rescue and INFO intact.
    start = text.index("#ifdef CONFIG_IDF_TARGET_ESP32S31\n    ethernet_init();")
    end = text.index("        uint8_t bytes[64];int count;", start)
    text = (
        text[:start]
        + """    lab_mode_init();
    mode_bench_init();
    char line[192];int pos=0;
    bool discard=false;
    while(true){
        mode_bench_poll();
        vTaskDelay(1);
"""
        + text[end:]
    )
    start = text.index("                    bool idle=idle_radio()&&!busy;")
    end = text.index("                pos=0;discard=false;", start)
    text = (
        text[:start]
        + """                    if (!strncmp(line,"WBR ",4)) {
                        mode_bench_bridge(line,answer,sizeof(answer));
                        emit(answer,strlen(answer));
                    } else if(line[0]=='M' && strcmp(line,"MINFO") && mode_bench_bridge_busy()){
                        emit("@ERR BUSY\\n",10);
                    } else if(lab_mode_command(line,true,answer,sizeof(answer))){
                        emit(answer,strlen(answer));
                        lab_mode_sent();
                    } else if (!strcmp(line,"INFO")) command(line);
                    else emit("@ERR MODE_ONLY\\n",15);
#endif
                }
"""
        + text[end:]
    )
    text = _once(
        text,
        "if(!bytes[j]||pos>=sizeof(line)-1)",
        "if(bytes[j]<32||bytes[j]>126||pos>=sizeof(line)-1)",
    )
    return '#include "mode_bench.h"\n' + text


def _iq(text):
    # Remove the ADC dispatcher entirely, leaving only the slot controller.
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
    text = _once(text, "static void handle_command(char *line);", "")
    text = _once(
        text, "    lab_mode_init();", "    lab_mode_init();\n    mode_bench_init();"
    )
    text = _once(
        text,
        "        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1) continue;",
        "        mode_bench_poll();\n        if (uart_read_bytes(UART_NUM_0, &ch, 1, 1) != 1) continue;",
    )
    return (
        '#include "mode_bench.h"\n'
        + text[: text.index("        handle_command(line);")]
        + r"""        if (!strcmp(line, "INFO")) reply(BURST_ID " 6 burst 16380\n");
        else reply("@ERR MODE_ONLY\n");
    }
}
"""
    )


def apply(source, mode, tmp, app):
    main = source / "main"
    folder = main if app == "iq" else source / "firmware/dual"
    for name in MODULES:
        shutil.copyfile(mode / name, folder / name)
    _authority(tmp, folder)
    original = mode.parents[1] / "main"
    text = (original / "modes.c").read_text(encoding="utf-8")
    peers = [
        line
        for line in text.splitlines()
        if line.startswith(
            ("static const uint8_t macs[][6]=", "static const uint8_t external0[6]=")
        )
    ]
    if len(peers) != 2:
        raise ValueError("Expected existing CSI peer roster")
    (folder / "mode_peers.h").write_text(
        "#include <stdint.h>\n" + "\n".join(peers) + "\n", encoding="ascii"
    )
    if app == "iq":
        shutil.copyfile(original / "lab_keys.h", folder / "lab_keys.h")
        receiver = main / "families/c5_c6_c61/receiver.c"
        src = "mode_bench.c"
    else:
        receiver = main / "modes.c"
        src = "../firmware/dual/mode_bench.c"
    transform = _iq if app == "iq" else _csi
    receiver.write_text(
        transform(receiver.read_text(encoding="utf-8")), encoding="utf-8", newline="\n"
    )
    cmake = main / "CMakeLists.txt"
    build = cmake.read_text(encoding="utf-8")
    build = _once(
        build, "idf_component_register(SRCS ", f'idf_component_register(SRCS "{src}" '
    )
    prefix = "REQUIRES ${dependencies}" if app == "iq" else "PRIV_REQUIRES esp_wifi"
    build = _once(build, prefix, prefix + " mbedtls")
    build += """
if(NOT LAB_IQ_MODE_BENCH)
    message(FATAL_ERROR "Maintenance requires explicit opt-in")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_MODE_BENCH=1)
"""
    cmake.write_text(build, encoding="utf-8", newline="\n")
