"""Dual-slot IQ app overlay against isolated synthetic and sealed source trees."""

from pathlib import Path

import pytest

from tools.acceptance.iq_build import OUT, restore
from tools.acceptance.iq_overlay import DEPS, ROOTS, apply_iq_overlay

MODE = Path(__file__).resolve().parents[1] / "firmware/dual"


def fixture(tree, target):
    main = tree / ROOTS[target] / "main"
    main.mkdir(parents=True)
    (tree / "manifest.json").write_text("{}")
    if target == "c5":
        receiver = main / "families/c5_c6_c61/receiver.c"
        receiver.parent.mkdir(parents=True)
        (main / "common").mkdir()
        (main / "common/burst_serial.c").write_text(
            "int burst_serial_poll_line(char *line);"
        )
        build = 'idf_component_register(SRCS "${receiver}" foo PRIV_INCLUDE_DIRS "common" REQUIRES ${dependencies})'
        text = r"""#include "driver/usb_serial_jtag.h"
static unsigned frequency_mhz=2412;
    esp_err_t e=nvs_flash_init();
    nvs_flash_erase();
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    (void)usb_serial_jtag_wait_tx_done(1);
    old_debug(line);
    else reply("ERR command\n");
}
"""
    else:
        receiver = main / "snapshot.c"
        build = "idf_component_register(SRCS snapshot.c PRIV_REQUIRES esp_wifi)"
        text = """    size_t max_pairs = heap_caps_get_largest_free_block(...);
    old_debug(line);
        uint8_t *buffer = heap_caps_malloc(...);
            if (export) {
                send_bytes(buffer, 2u * pairs);
            }
"""
    (main / "CMakeLists.txt").write_text(build)
    receiver.write_text(text)
    return main, receiver


def check(main, receiver, target):
    build = (main / "CMakeLists.txt").read_text()
    assert all(x in build for x in DEPS.split())
    assert "lab_mode.c" in build
    for name in ("lab_mode.h", "lab_mode.c"):
        assert (main / name).read_bytes() == (MODE / name).read_bytes()
    text = receiver.read_text()
    assert text.count("lab_mode_init();") == 1
    assert "char line[256]" in text and "discard = true" in text
    assert text.index("if (discard)") < text.index("lab_mode_command(line, true")
    assert text.index("uart_wait_tx_done") < text.index("lab_mode_sent();")
    for banned in (
        "nvs_flash_erase(",
        "old_debug(line)",
        "opt_command(line)",
        "iq8_probe_command(line)",
        "baud_command(line)",
    ):
        assert banned not in text
    if target == "c5":
        assert text.index("lab_mode_sent();") < text.index("handle_command(line);")
        assert '"FREQ 5785"' in text and '"IQ8CHAINLONG 179456 1797 8576 7424"' in text
        assert all(f'"FREQ {mhz}"' in text for mhz in (2412, 2437, 2462, 5785))
        assert "FREQ %u" not in text and "FREQEX " not in text
        assert "8576, 179456, 1797, 7424, NULL" in text
        assert "usb_serial_jtag_driver_install" not in text
        serial = (main / "common/burst_serial.c").read_text()
        assert "usb_serial" not in serial and "BAUD" not in serial
        assert (
            ".baud_rate = 4000000" in serial
            and "uart_set_pin(UART_NUM_0, 11, 12" in serial
        )
    else:
        assert text.index("lab_mode_sent();") < text.index('"REC 179456 1"')
        assert '"REC 8257536 1"' in text and "if (export)" not in text


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_only_explicit_commands_on_restored_copy(tmp_path, target):
    main, receiver = fixture(tmp_path, target)
    apply_iq_overlay(tmp_path, target, MODE)
    check(main, receiver, target)
    with pytest.raises(FileExistsError):
        apply_iq_overlay(tmp_path, target, MODE)


def test_source_drift_and_unsealed_checkout_blocked(tmp_path):
    with pytest.raises(ValueError):
        apply_iq_overlay(tmp_path, "c5", MODE)
    main, receiver = fixture(tmp_path, "s31")
    receiver.write_text("unknown")
    with pytest.raises(ValueError):
        apply_iq_overlay(tmp_path, "s31", MODE)
    assert not (main / "lab_mode.h").exists() and receiver.read_text() == "unknown"


@pytest.mark.skipif(
    not (OUT / "sources.zip").is_file(),
    reason="optional IQ-100 sealed baseline unavailable",
)
def test_restore_real_sealed_tree(tmp_path):
    tree = tmp_path / "src"
    restore(OUT / "sources.zip", tree)
    for target, source in (
        ("c5", "families/c5_c6_c61/receiver.c"),
        ("s31", "snapshot.c"),
    ):
        apply_iq_overlay(tree, target, MODE)
        main = tree / ROOTS[target] / "main"
        check(main, main / source, target)
