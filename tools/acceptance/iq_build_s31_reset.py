"""Dedicated S31 UART-only mode service with a ROM reset from CSI into IQ.

Source allowlist only. In particular there are no CSI credentials, PHY
initializers, radio components, Ethernet tasks, or IQ capture dispatchers.
"""

from . import iq_build

FLAG = "-DLAB_S31_RESET_BENCH=ON"
FILE = "s31_reset_uart.c"
MARKER = "CSI-LAB/S31/RESET/1/"
_CONFIG = """CONFIG_ESP_CONSOLE_UART_DEFAULT=y
CONFIG_ESP_CONSOLE_SECONDARY_NONE=y
CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_320=y
CONFIG_FREERTOS_HZ=1000
CONFIG_ESP_MAIN_TASK_STACK_SIZE=8192
CONFIG_COMPILER_OPTIMIZATION_PERF=y
CONFIG_LOG_DEFAULT_LEVEL_ERROR=y
"""
_IQ = """CONFIG_SPIRAM=y
CONFIG_SPIRAM_MODE_OCT=y
CONFIG_SPIRAM_SPEED_250M=y
CONFIG_SPIRAM_USE_CAPS_ALLOC=y
CONFIG_SPIRAM_BOOT_HW_INIT=y
CONFIG_SPIRAM_BOOT_INIT=y
CONFIG_SPIRAM_MEMTEST=y
# CONFIG_SPIRAM_IGNORE_NOTFOUND is not set
"""
_CMAKE = """
idf_component_register(SRCS "@DIR@s31_reset_uart.c" "@DIR@lab_mode.c"
    PRIV_INCLUDE_DIRS "@DIR@."
    PRIV_REQUIRES esp_driver_uart esp_timer app_update nvs_flash esp_system esp_hw_support esp_app_format esp_psram)
if(NOT LAB_S31_RESET_BENCH OR NOT IDF_TARGET STREQUAL "esp32s31")
    message(FATAL_ERROR "S31 UART-only bench requires explicit opt-in")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_S31_RESET_BENCH=1@CSI@)
"""


def _source(tree, app):
    return tree if app == "csi" else tree / iq_build.TARGETS["s31"][0]


def _files(mode, app):
    if app not in ("csi", "iq"):
        raise ValueError("S31 UART bench needs one CSI or IQ slot")
    csi = app == "csi"
    folder = "firmware/dual/" if csi else "main/"
    root = (mode.parents[1] / "CMakeLists.txt").read_text(encoding="utf8")
    if not csi:
        root = root.replace(
            "project(csi_dual)", "project(" + iq_build.TARGETS["s31"][1] + ")"
        )
    return {
        "CMakeLists.txt": root.encode(),
        "sdkconfig.defaults": (
            _CONFIG + ("# CONFIG_SPIRAM is not set\n" if csi else _IQ)
        ).encode(),
        "main/CMakeLists.txt": _CMAKE.replace(
            "@DIR@", "../firmware/dual/" if csi else ""
        )
        .replace("@CSI@", " LAB_CSI_IMAGE=1" if csi else "")
        .encode(),
        **{
            folder + name: (mode / name).read_bytes()
            for name in (FILE, "lab_mode.c", "lab_mode.h")
        },
    }


def stage(tree, mode, app):
    source = _source(tree, app)
    if tree.exists() or tree.is_symlink():
        raise ValueError("A fresh empty working tree is required")
    for name, data in _files(mode, app).items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return source, [FLAG]


def flags(app):
    settings = {
        "ESP_DEFAULT_CPU_FREQ_MHZ": 320,
        "ESP_CONSOLE_UART_DEFAULT": True,
        "FREERTOS_HZ": 1000,
        "SPIRAM": app == "iq",
    }
    if app == "iq":
        settings.update(
            SPIRAM_MODE_OCT=True,
            SPIRAM_SPEED=250,
            SPIRAM_USE_CAPS_ALLOC=True,
            SPIRAM_BOOT_HW_INIT=True,
            SPIRAM_BOOT_INIT=True,
            SPIRAM_MEMTEST=True,
            SPIRAM_IGNORE_NOTFOUND=False,
        )
    return settings


def markers(app):
    required = (f"@SRESET 1 {app} ", MARKER + app, "@ERR RESET_ONLY")
    if app == "csi":
        required += ("@CAP 1 2 ", "@LAB ", "S31_RESET_ONLY")
    return required


def check_markers(app, image, commands):
    other = "iq" if app == "csi" else "csi"
    forbidden = (
        MARKER + other,
        "@IPREP ",
        "@ISTAT ",
        "@IARM",
        "@WBR ",
        "ERR MODE_ONLY",
        "@IHOLD",
        "CSI-LAB/REMOTE/",
        "CSI-LAB/IH/",
        "CSI-LAB/IW/",
        "@ITRACE ",
        "@IFIRST ",
        "S31SNAP ",
        "REC 179456",
        "@ESR2 1",
        "STSTART",
        "DMA_SEQUENCE",
        "IQ8CHAINLONG",
    )
    required = commands + markers(app)
    if (
        app not in ("csi", "iq")
        or any(m.encode() not in image for m in required)
        or any(m.encode() in image for m in forbidden)
    ):
        raise ValueError("Missing or conflicting S31 reset bench commands")
    return required


def fingerprints(mode, app):
    return {name: iq_build.digest(data) for name, data in _files(mode, app).items()}


def evidence(source, mode, app, elf, elf_sha256, components):
    linked = set(components)
    if not {
        "app_update",
        "esp_driver_uart",
        "esp_psram",
        "main",
    } <= linked or linked & {
        "esp_wifi",
        "esp_phy",
        "esp_eth",
        "esp_netif",
        "lwip",
        "bt",
        "esp_coex",
    }:
        raise ValueError("Unexpected S31 reset bench components")
    expected = fingerprints(mode, app)
    if any(
        (source / name).is_symlink()
        or not (source / name).is_file()
        or iq_build.digest((source / name).read_bytes()) != sha
        for name, sha in expected.items()
    ):
        raise ValueError("S31 reset bench source differs from its allowlist")
    for folder in ("main", "firmware"):
        if any(
            path.is_symlink()
            or path.is_file()
            and path.relative_to(source).as_posix() not in expected
            for path in (source / folder).rglob("*")
        ):
            raise ValueError("Unexpected source in S31 reset bench")
    forbidden = (
        "esp_wifi_init",
        "esp_wifi_start",
        "esp_now_init",
        "esp_now_send",
        "esp_phy_enable",
        "esp_eth_start",
        "radio_configure",
    )
    expected_symbol = (
        b"esp_rom_software_reset_system\0" if app == "csi" else b"esp_psram_get_size\0"
    )
    if (
        expected_symbol not in elf
        or iq_build.digest(elf) != elf_sha256
        or any(name.encode() + b"\0" in elf for name in forbidden)
    ):
        raise ValueError(
            "S31 reset bench ELF mismatch or unexpected radio/network symbols"
        )
    return expected
