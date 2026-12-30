"""Build isolated CSI/IQ OTA slot candidates. No flashing, serial or network.

Activate the pinned ESP-IDF shell first, then from CSI_Lab:
python -m tools.acceptance.iq_dual_build --target s31 --app csi
Omit --app and --target for all four. Run iq_build seal before IQ builds.
CSI applications include local secrets. Build artifacts must remain private.
Use --target c5 --sync-bench for the isolated wired CH11 experiment only.
Use --target s31 --app csi --sync-bench for its TX-only controller.
Use --target s31 --s31-rx-bench for CH11 reception plus that CSI controller.
Use --target s31 --s31-reset-bench for two UART-only slot diagnostics.
Use --target s31 --app csi --s31-core-reset for quiet CSI with a ROM
reset on committed switch to the archived standard S31 IQ application.
Then --inspect the resulting directory and the original IQ work directory.
Use --target s31 --app iq --stream-bench for the separate wired receiver.
Use --target s31 --app iq --blocks-bench for its retained UART block transfer.
Use --target s31 --app iq --short-blocks for the dual-length IQB1 receiver.
Inspect with its quiet --s31-core-reset CSI slot. Never mix the two benches.
Use --iram-drain only with --target c5 --app iq, optionally with --sync-bench,
to place the handoff in IRAM while keeping the original capture parameters.
Additional C5 sync trials are mutually exclusive. --split-sixth changes the
sixth spill descriptor ordering, --short-ninth only changes the IARM schedule.
--tail-plan selects a 16-job IARM tail and puts two DMA helpers in IRAM.
--guard-plan uses an 8448-pair ninth window with the scheduler in IRAM.
--balance-plan aligns the eighth tail DMA job to a bank boundary and
places the 16 job records in internal RAM, with sample storage unchanged.
--trace-plan is the same balance schedule with read-only ITRACE 0..15
diagnostics available after a failed IARM receipt and before slot switching.
--short-plan declares 163840 pairs (8.192 ms) for IARM before capture.
It uses seven tail jobs. Direct IQ8CHAINLONG still requires 179456 pairs.
--priority-plan retains 179456 pairs and ITRACE but reserves internal SRAM
for jobs 8/10/12/14 before arming. It cannot run with a partial reservation.
--first-plan keeps this same priority layout and adds read-only IFIRST
reconstruction evidence after a failure. New sync-bench CSI applications
disable automatic presence announcements. Normal CSI builds keep them.
--retained-plan extends --first-plan with a wired hold until verified storage.
Use only with the retained client. Never mix with a normal sync receiver.
--retained-radio with --retained-plan builds the C5 frozen-buffer receiver.
With --mode-bench --target c5 --app csi it builds its separate read-only
UART bridge. Inspect each paired variant separately. Keep all images private.
--air-window additionally stages the separate IQB1 windowed readout pair.
--remote-snapshot is a distinct, one-shot CH11 passive variant with management
outside the sample window. Pair each side only with its mode-only companion.
Use --mode-bench --target c5 or --mode-bench --target s31 --app csi only
for isolated CH11 slot management. Neither variant can capture.
"""

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from . import (
    iq_blocks_overlay,
    iq_build,
    iq_build_s31_core,
    iq_build_s31_reset,
    iq_build_s31_rx,
)
from .iq_blocks_overlay import MARKERS as BLOCKS_MARKERS
from .iq_build_bench import (
    FIRST_PRIORITY_TAIL,
    NO_ANNOUNCE,
    PRIORITY_MARKER,
    PRIORITY_TAIL,
    SHORT_MARKER,
    SHORT_PAIRS,
    SHORT_TAIL,
    TAIL_PLANS,
)
from .iq_build_retained import MARKERS as RETAINED_MARKERS
from .iq_build_retained import REQUIRED as RETAINED_REQUIRED

ROOT = iq_build.ROOT
MODE = ROOT / "firmware/dual"
OUT = ROOT / "output/iq-dual"
TMP = ROOT / "tmp"
KEYS = ("ether_key.h", "lab_keys.h")
CSI_SOURCES = (
    "CMakeLists.txt",
    "modes.c",
    "board_info.h",
    "cache_range.h",
    "control.h",
    "die_temp.h",
    "ether.h",
    "frame_cache.h",
    "readout.h",
    *KEYS,
)
TABLE_SHA256 = "09c290b3288dc94bf2c7f4481ba18dd765786de9e2d19fcabb78f33cccc31ef9"
SLOTS = {"csi": 0x10000, "iq": 0x210000}
SLOT_SIZE = 0x200000
STREAM_MARKERS = ("STINFO", "STSTART", "STSTOP", "@ESR2 1")
STREAM_CONFIG = {
    "ETH_USE_ESP32_EMAC": True,
    "ETH_USE_SPI_ETHERNET": False,
    "ETH_DMA_RX_BUFFER_NUM": 4,
    "ETH_DMA_TX_BUFFER_NUM": 12,
    "ETH_DMA_BUFFER_SIZE": 1536,
    "ETH_IRAM_OPTIMIZATION": True,
    "ETH_TRANSMIT_MUTEX": True,
    "LWIP_TCPIP_TASK_AFFINITY_CPU0": True,
    "SPIRAM_XIP_FROM_PSRAM": False,
}
COMMANDS = ("@MODE 1 ", "MCONFIRM", "MPREP", "MCOMMIT", "MABORT")
IQ_MARKERS = {
    "c5": (
        "FREQ 5785",
        "FREQ 2412",
        "FREQ 2437",
        "FREQ 2462",
        "IQ8CHAINLONG 179456 1797 8576 7424",
        "signature %u",
    ),
    "s31": ("S31SNAP %u %u %zu", "REC 179456 1", "REC 8257536 1", "DMA_SEQUENCE"),
}


def defaults(source, target, app, *, stream_bench=False):
    common = source / "sdkconfig.defaults"
    files = [common, source / ("sdkconfig.defaults.esp32" + target)]
    lines = [
        line
        for file in files
        if file.is_file()
        for line in file.read_text(encoding="utf-8").splitlines()
    ]
    exclude = ["ESPTOOLPY_FLASHSIZE", "PARTITION_TABLE_", "BOOTLOADER_LOG_LEVEL"]
    extra = [
        "ESPTOOLPY_FLASHSIZE_16MB=y",
        "PARTITION_TABLE_CUSTOM=y",
        'PARTITION_TABLE_CUSTOM_FILENAME="partitions.csv"',
        "PARTITION_TABLE_OFFSET=0x8000",
        "BOOTLOADER_APP_ROLLBACK_ENABLE=y",
        "BOOTLOADER_LOG_LEVEL_NONE=y",
    ]
    if target == "c5" and app == "iq":
        exclude.append("ESP_CONSOLE_")
        extra += ["ESP_CONSOLE_NONE=y", "ESP_CONSOLE_SECONDARY_NONE=y"]
    if stream_bench:
        exclude.extend(("ETH_", "LWIP_TCPIP_TASK_AFFINITY", "SPIRAM_XIP_FROM_PSRAM"))
        for name, value in STREAM_CONFIG.items():
            setting = ("y" if value else "n") if isinstance(value, bool) else value
            extra.append(f"{name}={setting}")
    clean = [
        line
        for line in lines
        if not line.removeprefix("# ").startswith(
            tuple("CONFIG_" + key for key in exclude)
        )
    ]
    return "\n".join([*clean, *("CONFIG_" + key for key in extra), ""])


def stage(
    run,
    target,
    app,
    *,
    sync_bench=False,
    stream_bench=False,
    mode_bench=False,
    iram_drain=False,
    blocks_bench=False,
    split_sixth=False,
    short_ninth=False,
    tail_plan=False,
    s31_rx_bench=False,
    retained_radio=False,
    air_window=False,
    remote_snapshot=False,
    s31_reset_bench=False,
    s31_core_reset=False,
    short_blocks=False,
):
    if short_blocks:
        if (target, app) != ("s31", "iq") or blocks_bench or s31_rx_bench:
            raise ValueError("Dual-length blocks require a dedicated S31 IQ candidate")
        blocks_bench = True
    if (s31_reset_bench or s31_core_reset) and (
        target != "s31"
        or (s31_core_reset and (app != "csi" or s31_reset_bench))
        or any(
            (
                sync_bench,
                stream_bench,
                mode_bench,
                iram_drain,
                blocks_bench,
                split_sixth,
                short_ninth,
                tail_plan,
                s31_rx_bench,
                retained_radio,
                air_window,
                remote_snapshot,
            )
        )
    ):
        raise ValueError("S31 reset bench must be isolated")
    if remote_snapshot and not air_window:
        raise ValueError("A remote snapshot requires windowed readout")
    if air_window and not retained_radio:
        raise ValueError("Windowed transfer requires retained radio")
    if retained_radio and not (
        target == "c5"
        and ((app == "iq" and tail_plan == "retained") or (app == "csi" and mode_bench))
    ):
        raise ValueError(
            "Retained radio requires C5 retained IQ or a dedicated mode bridge"
        )
    if s31_rx_bench and (
        target != "s31"
        or app not in ("iq", "csi")
        or sync_bench
        or mode_bench
        or blocks_bench
        or stream_bench
    ):
        raise ValueError("S31 reference receiver requires a dedicated build")
    if tail_plan and (short_ninth or split_sixth or not (sync_bench and iram_drain)):
        raise ValueError("Explicit tail requires unsplit C5 IRAM sync receiver")
    if tail_plan == "retained" and (target, app) != ("c5", "iq"):
        raise ValueError("Retention requires a dedicated C5 IQ receiver")
    if short_ninth and (split_sixth or not (sync_bench and iram_drain)):
        raise ValueError("Short ninth requires unsplit C5 IRAM sync receiver")
    if split_sixth and not (sync_bench and iram_drain):
        raise ValueError("Split sixth requires C5 IRAM sync receiver")
    if blocks_bench and (
        sync_bench or stream_bench or mode_bench or (target, app) != ("s31", "iq")
    ):
        raise ValueError("Retained blocks require a dedicated S31 IQ build")
    if iram_drain and (target != "c5" or app != "iq" or stream_bench or mode_bench):
        raise ValueError("IRAM handoff requires C5 IQ")
    if mode_bench and (sync_bench or stream_bench or (target, app) == ("s31", "iq")):
        raise ValueError("Mode bench supports C5 and S31 CSI only")
    if stream_bench and (sync_bench or (target, app) != ("s31", "iq")):
        raise ValueError("Wired stream requires a dedicated S31 IQ build")
    if sync_bench and target != "c5" and (target, app) != ("s31", "csi"):
        raise ValueError("CH11 IQ receiver bench requires C5")
    tree = run / "src"
    if s31_reset_bench:
        source, flags = iq_build_s31_reset.stage(tree, MODE, app)
    elif app == "csi":
        source = tree
        (source / "main").mkdir(parents=True)
        for name in (
            "CMakeLists.txt",
            "sdkconfig.defaults",
            "sdkconfig.defaults.esp32" + target,
        ):
            shutil.copyfile(ROOT / name, source / name)
        for name in CSI_SOURCES:
            shutil.copyfile(ROOT / "main" / name, source / "main" / name)
        mode = source / "firmware/dual"
        mode.mkdir(parents=True)
        for name in ("lab_mode.h", "lab_mode.c"):
            shutil.copyfile(MODE / name, mode / name)
        flags = ["-DCSI_MULTI=ON", "-DLAB_DUAL_MODE=ON"]
        if s31_core_reset:
            iq_build_s31_core.apply(source, ROOT, MODE)
            flags.append(iq_build_s31_core.FLAG)
    else:
        from .iq_overlay import apply_iq_overlay

        iq_build.restore(iq_build.OUT / "sources.zip", tree)
        apply_iq_overlay(tree, target, MODE)
        folder, _, opts = iq_build.TARGETS[target]
        source = tree / folder
        flags = [opt for opt in opts if not opt.startswith("-DSDKCONFIG_DEFAULTS=")]
    if s31_rx_bench and app == "iq":
        iq_build_s31_rx.apply(source, MODE)
        flags.append("-DLAB_S31_RX_BENCH=ON")
    if sync_bench or (s31_rx_bench and app == "csi"):
        from . import iq_build_bench

        iq_build_bench.apply(source, tree, MODE, app)
        flags.append("-DLAB_IQ_SYNC_BENCH=ON")
    if iram_drain:
        from .iq_build_bench import apply_iram_drain

        apply_iram_drain(tree)
    if split_sixth:
        from .iq_build_bench import apply_split_sixth

        apply_split_sixth(tree)
    if short_ninth:
        from .iq_build_bench import apply_short_ninth

        apply_short_ninth(source)
    if tail_plan:
        from .iq_build_bench import apply_tail_plan

        variant = {"trace": "balance", "first": "priority", "retained": "priority"}.get(
            tail_plan, tail_plan
        )
        apply_tail_plan(source, tree, plan=variant)
        if tail_plan in ("trace", "priority", "first", "retained"):
            from . import iq_build_trace

            iq_build_trace.apply(source, tree)
            if tail_plan in ("first", "retained"):
                iq_build_trace.apply_first(source, tree)
            if tail_plan == "retained":
                from . import iq_build_retained

                iq_build_retained.apply(source, tree, MODE)
                flags.append(iq_build_retained.FLAG)
    if mode_bench:
        from . import iq_build_mode

        iq_build_mode.apply(source, MODE, TMP, app)
        flags.append("-DLAB_IQ_MODE_BENCH=ON")
    if retained_radio:
        from . import iq_build_retained_radio as radio

        radio.apply(source, tree, MODE, TMP, app)
        flags.append(radio.FLAG)
        if air_window:
            from . import iq_build_air_window as window

            window.apply(source, tree, MODE, TMP, app)
            flags.append(window.FLAG)
            if remote_snapshot:
                from . import iq_build_remote as remote

                remote.apply(source, tree, MODE, TMP, app)
                flags.append(remote.FLAG)
    if blocks_bench:
        from .iq_blocks_overlay import SHORT_FLAG, apply_blocks_overlay

        if short_blocks:
            apply_blocks_overlay(tree, short_blocks=True)
            flags.append(SHORT_FLAG)
        else:
            apply_blocks_overlay(tree)
    if stream_bench:
        from .iq_stream_overlay import apply_stream_overlay

        apply_stream_overlay(tree)
        with (source / "main/CMakeLists.txt").open(
            "a", encoding="utf-8", newline="\n"
        ) as fp:
            fp.write("""
if(NOT LAB_IQ_STREAM_BENCH OR NOT IDF_TARGET STREQUAL "esp32s31")
    message(FATAL_ERROR "S31 IQ stream bench requires explicit opt-in")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_IQ_STREAM_BENCH=1)
""")
        flags.append("-DLAB_IQ_STREAM_BENCH=ON")
    shutil.copyfile(MODE / "partitions.csv", source / "partitions.csv")
    (source / "dual.defaults").write_text(
        defaults(source, target, app, stream_bench=stream_bench), encoding="utf-8"
    )
    return source, flags


def check_config(
    config,
    target,
    app=None,
    *,
    stream_bench=False,
    s31_rx_bench=False,
    s31_reset_bench=False,
):
    expected = {
        "IDF_TARGET": "esp32" + target,
        "BOOTLOADER_APP_ROLLBACK_ENABLE": True,
        "BOOTLOADER_LOG_LEVEL": 0,
        "BOOTLOADER_OFFSET_IN_FLASH": 0x2000,
        "PARTITION_TABLE_CUSTOM": True,
        "PARTITION_TABLE_OFFSET": 0x8000,
        "ESPTOOLPY_FLASHSIZE": "16MB",
        "ESPTOOLPY_FLASHFREQ": "80m",
        "ESPTOOLPY_FLASHMODE": "dio",
    }
    if s31_reset_bench:
        if (
            target != "s31"
            or stream_bench
            or s31_rx_bench
            or app not in (None, "csi", "iq")
        ):
            raise ValueError("Incompatible S31 reset settings")
        if app:
            expected.update(iq_build_s31_reset.flags(app))
    elif app == "csi":
        expected["ESP_WIFI_CSI_ENABLED"] = True
    elif app == "iq":
        expected["SPIRAM"] = True
        expected["ESP_DEFAULT_CPU_FREQ_MHZ"] = 240 if target == "c5" else 320
        expected["SPIRAM_SPEED"] = 120 if target == "c5" else 250
        if target == "c5":
            expected["ESP_CONSOLE_NONE"] = True
        if stream_bench:
            expected.update(STREAM_CONFIG)
        if s31_rx_bench:
            expected.update(FREERTOS_UNICORE=False, FREERTOS_HZ=1000)
    wrong = [k for k, v in expected.items() if config.get(k) != v]
    if wrong:
        raise ValueError(f"Invalid dual-slot {target} {app or 'bootloader'}: {wrong}")
    return expected


def check_image(
    image,
    target,
    app=None,
    *,
    sync_bench=False,
    stream_bench=False,
    mode_bench=False,
    blocks_bench=False,
    s31_rx_bench=False,
    radio_group=None,
    air_window=False,
    remote_snapshot=False,
    s31_reset_bench=False,
    s31_core_reset=False,
    short_blocks=False,
):
    limit = SLOT_SIZE if app else 0x8000 - 0x2000
    # ESP image header: DIO, 16 MiB / 80 MHz, expected chip, appended digest.
    if (
        len(image) < 208
        or len(image) > limit
        or image[0] != 0xE9
        or image[2:4] != b"\x02\x4f"
        or image[23] != 1
        or int.from_bytes(image[12:14], "little") != iq_build.CHIP_IDS[target]
        or iq_build.digest(image[:-32]) != image[-32:].hex()
    ):
        raise ValueError(
            f"Invalid {target} {app or 'bootloader'} size, header or digest"
        )
    result = {
        "bytes": len(image),
        "free_bytes": limit - len(image),
        "sha256": iq_build.digest(image),
    }
    if app:
        from .iq_build_bench import MARKERS, OPTIONAL_TX_MARKERS

        project = "csi_dual" if app == "csi" else iq_build.TARGETS[target][1]
        if (
            image[32:36] != bytes.fromhex("3254cdab")
            or image[80:112].split(b"\0")[0] != project.encode()
            or image[144:176].split(b"\0")[0] != b"v6.1"
            or not any(image[176:208])
        ):
            raise ValueError("Invalid application descriptor")
        if short_blocks != (iq_blocks_overlay.SHORT_MARKER.encode() in image) or (
            short_blocks and (not blocks_bench or (target, app) != ("s31", "iq"))
        ):
            raise ValueError("Unexpected dual-length IQB1 image")
        if s31_core_reset != (iq_build_s31_core.MARKER.encode() in image) or (
            s31_core_reset
            and (
                (target, app) != ("s31", "csi")
                or radio_group is not None
                or any(
                    (
                        sync_bench,
                        stream_bench,
                        mode_bench,
                        blocks_bench,
                        s31_rx_bench,
                        air_window,
                        remote_snapshot,
                        s31_reset_bench,
                    )
                )
            )
        ):
            raise ValueError("Unexpected S31 core reset capability")
        if s31_reset_bench:
            if (
                target != "s31"
                or radio_group is not None
                or any(
                    (
                        sync_bench,
                        stream_bench,
                        mode_bench,
                        blocks_bench,
                        s31_rx_bench,
                        air_window,
                        remote_snapshot,
                    )
                )
            ):
                raise ValueError("Incompatible S31 reset image")
            required = iq_build_s31_reset.check_markers(app, image, COMMANDS)
            result.update(
                elf_sha256=image[176:208].hex(), offset=SLOTS[app], commands=required
            )
            return result
        if iq_build_s31_reset.MARKER.encode() in image or b"@SRESET 1 " in image:
            raise ValueError("Unexpected S31 reset image")
        if remote_snapshot:
            from .iq_remote_manifest import image_markers

            if (
                not mode_bench
                or not air_window
                or target != "c5"
                or stream_bench
                or blocks_bench
                or s31_rx_bench
                or sync_bench != (app == "iq")
            ):
                raise ValueError("Incompatible remote snapshot staging")
            required = image_markers(app, radio_group, image)
            result.update(
                elf_sha256=image[176:208].hex(), offset=SLOTS[app], commands=required
            )
            return result
        if b"CSI-LAB/REMOTE/" in image or b"WSNAP " in image or b"WFREE " in image:
            raise ValueError("Unexpected remote snapshot image")
        required = COMMANDS + (IQ_MARKERS[target] if app == "iq" else ("@LAB ",))
        if s31_core_reset:
            required += (iq_build_s31_core.MARKER,)
        if mode_bench:
            from . import iq_build_mode

            if sync_bench or stream_bench or (target, app) == ("s31", "iq"):
                raise ValueError("Incompatible maintenance image")
            if app == "iq":
                if b"IQ8CHAINLONG " in image:
                    raise ValueError("Unexpected ADC dispatcher in mode-only build")
                required = COMMANDS
            required += iq_build_mode.MARKERS[app]
        elif b"ERR MODE_ONLY" in image:
            raise ValueError("Unexpected maintenance marker")
        if s31_rx_bench:
            if (
                (target, app) != ("s31", "iq")
                or stream_bench
                or mode_bench
                or blocks_bench
            ):
                raise ValueError("S31 reference receiver requires a dedicated IQ image")
            required += (iq_build_s31_rx.MARKER,)
        elif iq_build_s31_rx.MARKER.encode() in image:
            raise ValueError("Unexpected S31 reference receiver")
        if sync_bench or s31_rx_bench:
            if not s31_rx_bench and target != "c5" and (target, app) != ("s31", "csi"):
                raise ValueError("CH11 IQ receiver bench requires C5")
            required += MARKERS[app]
            if app == "csi":
                required += tuple(s for s in OPTIONAL_TX_MARKERS if s.encode() in image)
        elif any(s.encode() in image for s in MARKERS[app][:2] + OPTIONAL_TX_MARKERS):
            raise ValueError("Unexpected bench markers in non-bench image")
        if b"@IFIRST 1 " in image:
            if not sync_bench or (target, app) != ("c5", "iq"):
                raise ValueError("Unexpected C5 reconstruction diagnostics")
            required += ("@IFIRST 1 ", "@ITRACE 1 ", PRIORITY_MARKER)
        if any(marker.encode() in image for marker in RETAINED_MARKERS):
            if "@IFIRST 1 " not in required:
                raise ValueError("Retention requires the C5 first anomaly build")
            required += RETAINED_MARKERS
        if b"ERR IHGET" in image:
            if RETAINED_MARKERS[0] not in required:
                raise ValueError("IQB1 readback requires retained C5 firmware")
            required += ("ERR IHGET",)
        if NO_ANNOUNCE.encode() in image and app != "csi":
            raise ValueError("Unexpected CSI heartbeat marker in IQ image")
        if stream_bench:
            if sync_bench or (target, app) != ("s31", "iq"):
                raise ValueError("Wired stream requires a dedicated S31 IQ build")
            required += STREAM_MARKERS
        elif any(s.encode() in image for s in STREAM_MARKERS):
            raise ValueError("Unexpected stream marker in non-stream image")
        if blocks_bench:
            if (
                sync_bench
                or stream_bench
                or mode_bench
                or (target, app) != ("s31", "iq")
            ):
                raise ValueError("Retained blocks require a dedicated S31 IQ build")
            required += BLOCKS_MARKERS
            if short_blocks:
                required += (iq_blocks_overlay.SHORT_MARKER,)
        elif any(s.encode() in image for s in BLOCKS_MARKERS):
            raise ValueError("Unexpected blocks marker in non-blocks image")
        if radio_group is not None:
            from . import iq_build_retained_radio as radio

            role = "LEAF" if app == "iq" else "BRIDGE"
            if (
                target != "c5"
                or len(radio_group) != 32
                or set(radio_group) - set("0123456789abcdef")
                or f"CSI-LAB/IH/{role}/1/{radio_group}".encode() not in image
                or (app == "iq" and "ERR IHGET" not in required)
                or (app == "csi" and not mode_bench)
            ):
                raise ValueError("Invalid retained radio role or group")
            required += radio.MARKERS[app]
            if air_window:
                from . import iq_build_air_window as window

                if f"CSI-LAB/IW/{role}/1/{radio_group}".encode() not in image:
                    raise ValueError("Unexpected windowed image role or group")
                required += window.MARKERS[app]
        if air_window != (b"CSI-LAB/IW/" in image) or (air_window and not radio_group):
            raise ValueError("Unexpected windowed transfer capability")
        if radio_group is None and (
            b"CSI-LAB/IH/" in image or b"@IHLINK 1 " in image or b"IHPART " in image
        ):
            raise ValueError("Unexpected retained radio capability")
        missing = [name for name in required if name.encode() not in image]
        if missing:
            raise ValueError(f"{target} {app} command markers missing: {missing}")
        result.update(
            elf_sha256=image[176:208].hex(), offset=SLOTS[app], commands=required
        )
    return result


def report(run, *, for_s31_core=False, for_short_blocks=False):
    run = run.resolve()
    if run.parent != TMP or not run.name.startswith("iq-dual"):
        raise ValueError("Expected local iq-dual work directory")
    b = run / "b"
    desc = json.loads((b / "project_description.json").read_bytes())
    iq_build.check_idf(Path(desc["idf_path"]))
    target = desc["target"].removeprefix("esp32")
    app = "csi" if desc["project_name"] == "csi_dual" else "iq"
    source = run / "src"
    mode = source / "firmware/dual"
    name = "csi_dual"
    if app == "iq":
        folder, name, _ = iq_build.TARGETS[target]
        source /= folder
        mode = source / "main"
    if (
        Path(desc["project_path"]).resolve() != source
        or desc["app_bin"] != name + ".bin"
    ):
        raise ValueError("Not the expected isolated application")
    table = (b / "partition_table/partition-table.bin").read_bytes()
    if iq_build.digest(table) != TABLE_SHA256:
        raise ValueError("Unexpected dual-slot partition table")
    sync_bench = (mode / "iq_tx_wire.h").is_file()
    s31_reset_bench = (mode / iq_build_s31_reset.FILE).is_file()
    s31_core_reset = (mode / iq_build_s31_core.FILE).is_file()
    s31_rx_bench = (mode / "iq_rx_s31.h").is_file()
    stream_bench = (mode / "s31_stream.c").is_file()
    blocks_bench = (mode / "s31_blocks.inc").is_file()
    short_blocks = (mode / iq_blocks_overlay.PLAN.name).is_file()
    if for_short_blocks and not (short_blocks or s31_core_reset):
        raise ValueError("Dual-length IQB1 requires quiet S31 CSI and short blocks IQ")
    mode_bench = (mode / "mode_bench.c").is_file()
    radio_group = None
    air_window = (mode / "iq_air_window.h").is_file()
    remote_snapshot = (mode / "iq_remote.h").is_file()
    if (mode / "lm_read.c").is_file():
        radio_group = (mode / "mode_group.id").read_text(encoding="ascii")
    for path, role in ((b / "bootloader", None), (b, app)):
        config = check_config(
            json.loads((path / "config/sdkconfig.json").read_bytes()),
            target,
            role,
            stream_bench=stream_bench,
            s31_rx_bench=s31_rx_bench,
            s31_reset_bench=s31_reset_bench,
        )
    app_data = (b / (name + ".bin")).read_bytes()
    application = check_image(
        app_data,
        target,
        app,
        sync_bench=sync_bench,
        stream_bench=stream_bench,
        mode_bench=mode_bench,
        blocks_bench=blocks_bench,
        s31_rx_bench=s31_rx_bench,
        radio_group=radio_group,
        air_window=air_window,
        remote_snapshot=remote_snapshot,
        s31_reset_bench=s31_reset_bench,
        s31_core_reset=s31_core_reset,
        short_blocks=short_blocks,
    )
    loader = check_image((b / "bootloader/bootloader.bin").read_bytes(), target)
    result = {
        "target": target,
        "app": app,
        "idf_commit": iq_build.IDF,
        "configuration": config,
        "partition_sha256": TABLE_SHA256,
        "mode_sources": {
            f: iq_build.digest((mode / f).read_bytes())
            for f in ("lab_mode.h", "lab_mode.c")
        },
        "image": application,
        "bootloader": loader,
        "work": run.name,
        "hardware_tested": False,
    }
    if s31_reset_bench:
        result["s31_reset_bench"] = True
        result["reset_sources"] = iq_build_s31_reset.evidence(
            source,
            MODE,
            app,
            (b / (name + ".elf")).read_bytes(),
            application["elf_sha256"],
            desc.get("build_components", ()),
        )
    if s31_core_reset:
        result["s31_core_reset"] = True
        result["core_sources"] = iq_build_s31_core.evidence(
            source,
            ROOT,
            MODE,
            (b / (name + ".elf")).read_bytes(),
            application["elf_sha256"],
        )
    elif for_s31_core and (
        (target, app) != ("s31", "iq")
        or application["sha256"] != iq_build_s31_core.IQ_SHA256
    ):
        raise ValueError("S31 core reset accepts only the archived standard IQ image")
    if sync_bench:
        from .iq_build_bench import FILES

        files = iq_build_s31_rx.FILES if s31_rx_bench else FILES[app]
        result["bench_sources"] = {
            f: iq_build.digest((mode / f).read_bytes()) for f in files
        }
    if s31_rx_bench:
        if (
            not sync_bench
            or iq_build.digest((b / (name + ".elf")).read_bytes())
            != application["elf_sha256"]
        ):
            raise ValueError(
                "S31 reference receiver is missing its wire or matching ELF"
            )
        parser = iq_build_s31_rx.parser(
            (mode / "iq_rx_bench.h").read_text(encoding="utf-8")
        )
        if parser != (mode / "s31_rx_parse.inc").read_text(encoding="utf-8"):
            raise ValueError("Unexpected S31 IARM parser")
        result["s31_rx_bench"] = True
        result["s31_rx_overlay"] = {
            f: iq_build.digest((mode / f).read_bytes())
            for f in ("snapshot.c", "radio.inc", "s31_rx_parse.inc", "CMakeLists.txt")
        }
    if stream_bench:
        result["stream_sources"] = {
            f: iq_build.digest((mode / f).read_bytes())
            for f in ("s31_stream.c", "s31_stream.h", "s31_pump.inc", "s31_phy.inc")
        }
    if short_blocks:
        result["blocks_sources"] = iq_blocks_overlay.verify_short(
            mode, (b / (name + ".elf")).read_bytes(), application["elf_sha256"]
        )
        result["short_blocks"] = True
        result["short_sources"] = iq_blocks_overlay.SHORT_SOURCES.copy()
    elif blocks_bench:
        result["blocks_sources"] = {
            "s31_blocks.inc": iq_build.digest((mode / "s31_blocks.inc").read_bytes())
        }
    if mode_bench:
        from .iq_build_mode import MODULES

        result["maintenance_sources"] = {
            f: iq_build.digest((mode / f).read_bytes()) for f in MODULES
        }
        public_id = (mode / "mode_group.id").read_text(encoding="ascii")
        if len(public_id) != 32 or not set(public_id) <= set("0123456789abcdef"):
            raise ValueError("Invalid maintenance group identifier")
        result["mode_group"] = public_id
    if radio_group is not None:
        from . import iq_build_retained_radio as radio

        if (
            iq_build.digest((b / (name + ".elf")).read_bytes())
            != application["elf_sha256"]
        ):
            raise ValueError("Retained radio ELF does not match the image")
        result["radio_sources"] = radio.evidence(mode, MODE, app)
        result["radio_group"] = radio_group
        if air_window:
            from . import iq_build_air_window as window

            result["window_sources"] = window.evidence(mode, MODE, app)
            if remote_snapshot:
                from . import iq_build_remote as remote

                result["remote_sources"] = remote.evidence(mode, MODE, app)
                result["remote_snapshot"] = True
    chain = run / "src/espsoup_iq8/iq8_chain.h"
    iram_drain = (
        target == "c5"
        and app == "iq"
        and chain.is_file()
        and (
            "IRAM_ATTR __attribute__((noinline)) bool iq8_chain_drain("
            in chain.read_text(encoding="utf-8")
        )
    )
    if iram_drain:
        if (
            iq_build.digest((b / (name + ".elf")).read_bytes())
            != application["elf_sha256"]
        ):
            raise ValueError("IRAM candidate ELF does not match its application")
        result["iram_drain"] = True
        result["iq8_chain_sha256"] = iq_build.digest(chain.read_bytes())
        if "IQ8_HANDOFF_HEAD = 256" in chain.read_text(encoding="utf-8"):
            result["split_sixth"] = True
        receiver = source / "main/families/c5_c6_c61/receiver.c"
        code = receiver.read_text(encoding="utf-8")
        exact = "static const unsigned anchor_tail[] = {" in code
        if sync_bench and (exact or "8320, 179456, 1797, 7424, " in code):
            if result.get("split_sixth"):
                raise ValueError("Conflicting handoff trials")
            result["anchor_ninth_pairs"] = 8320
            if exact:
                raw = code.split("static const unsigned anchor_tail[] = {", 1)[1].split(
                    "};", 1
                )[0]
                result["anchor_tail"] = [int(v) for v in raw.split(", ")]
                known = {**TAIL_PLANS, "priority1": (8640, FIRST_PRIORITY_TAIL)}
                for plan, (ninth, lengths) in known.items():
                    pairs = SHORT_PAIRS if plan == "short" else 179456
                    if (
                        tuple(result["anchor_tail"]) == lengths
                        and f"{ninth}, {pairs}, 1797, {lengths[0]}, anchor_tail);"
                        in code
                    ):
                        result["anchor_ninth_pairs"] = ninth
                        if plan == "short":
                            result["anchor_pairs"] = SHORT_PAIRS
                        break
                else:
                    raise ValueError("Unrecognized exact anchor tail")
                if ninth == 8640:
                    from . import iq_build_trace

                    probe = (chain.parent / "iq8_probe.h").read_bytes()
                    if (
                        f"static DRAM_ATTR iq8_chain_job_t anchor_jobs[{len(lengths)}];".encode()
                        not in probe
                    ):
                        raise ValueError("Missing internal job table")
                    result["iq8_probe_sha256"] = iq_build.digest(probe)
                    if iq_build_trace.verify(code, probe, app_data):
                        result["trace_plan"] = True
                    if plan in ("priority", "priority1"):
                        if b"late_sram && staged_jobs != 4" not in probe:
                            raise ValueError("Missing priority SRAM reservation")
                        result["priority_plan"] = True
                result["iq8_reverse_sha256"] = iq_build.digest(
                    (chain.parent / "iq8_reverse.h").read_bytes()
                )
    if b"@ITRACE 1 " in app_data and not result.get("trace_plan"):
        raise ValueError("Unexpected tail trace variant")
    check_short_plan(result, app_data)
    if remote_snapshot and app == "iq":
        if (
            not result.get("trace_plan")
            or _tail_variant(result) != "priority"
            or tuple(result["anchor_tail"]) != PRIORITY_TAIL
            or result.get("anchor_ninth_pairs") != 8640
            or struct.pack("<16I", *PRIORITY_TAIL) not in app_data
        ):
            raise ValueError("Remote snapshot requires the full 179456-pair DMA plan")
    else:
        check_priority_plan(result, app_data)
    if "@IFIRST 1 " in application["commands"] and _tail_variant(result) != "priority":
        raise ValueError("First anomaly diagnostics require the second priority plan")
    retained = (mode / "iq_retained.h").is_file()
    if retained != (RETAINED_MARKERS[0] in application["commands"]):
        raise ValueError("Retention source and image disagree")
    if retained:
        result["bench_sources"]["iq_retained.h"] = iq_build.digest(
            (mode / "iq_retained.h").read_bytes()
        )
        result["retained_bench"] = True
        has_reader = b"ERR IHGET" in (mode / "iq_retained.h").read_bytes()
        if has_reader != ("ERR IHGET" in application["commands"]):
            raise ValueError("C5 retained block reader and image disagree")
    if app == "csi" and sync_bench:
        declared = NO_ANNOUNCE in (source / "main/control.h").read_text(
            encoding="utf-8"
        )
        if declared != (NO_ANNOUNCE in application["commands"]):
            raise ValueError("Heartbeat suppression source and image disagree")
    out = report_directory(
        sync_bench,
        stream_bench,
        mode_bench,
        iram_drain,
        blocks_bench,
        result.get("split_sixth"),
        result.get("anchor_ninth_pairs"),
        _tail_variant(result),
        s31_rx_bench=s31_rx_bench,
        c5_ready=target == "c5" and "@IREADY " in application["commands"],
        c5_callback=target == "c5" and "@IPREPC " in application["commands"],
        latency="@ILAT " in application["commands"],
        quiet=NO_ANNOUNCE in application["commands"],
        first="@IFIRST 1 " in application["commands"],
        retained=retained,
        readback="ERR IHGET" in application["commands"],
        radio_app=app if radio_group else None,
        air_window=air_window,
        remote_snapshot=remote_snapshot,
        s31_reset_bench=s31_reset_bench,
        s31_core_reset=s31_core_reset or for_s31_core,
        short_blocks=short_blocks or for_short_blocks,
    )
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{target}-{app}-{application['sha256'][:16]}.json"
    # CSI .bin embeds local key material. Never copy binaries, keys, logs or
    # compiler inputs to the report directory.
    path.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(path, application["bytes"], application["sha256"], flush=True)
    return result


def check_short_plan(result, image):
    declared = "anchor_pairs" in result
    if declared != (SHORT_MARKER.encode() in image):
        raise ValueError("Short IARM source and image disagree")
    if declared and (
        result["anchor_pairs"] != SHORT_PAIRS
        or result.get("trace_plan")
        or result.get("anchor_ninth_pairs") != 8640
        or tuple(result.get("anchor_tail", ())) != SHORT_TAIL
        or struct.pack("<7I", *SHORT_TAIL) not in image
    ):
        raise ValueError("Invalid short IARM plan")


def check_priority_plan(result, image):
    declared = result.get("priority_plan", False)
    tail = tuple(result.get("anchor_tail", ()))
    if declared != (PRIORITY_MARKER.encode() in image):
        raise ValueError("Priority IARM source and image disagree")
    if declared and (
        not result.get("trace_plan")
        or "anchor_pairs" in result
        or result.get("anchor_ninth_pairs") != 8640
        or tail not in (FIRST_PRIORITY_TAIL, PRIORITY_TAIL)
        or struct.pack("<16I", *tail) not in image
    ):
        raise ValueError("Invalid priority IARM plan")


def _tail_variant(result):
    if result.get("priority_plan"):
        return (
            "priority1"
            if tuple(result["anchor_tail"]) == FIRST_PRIORITY_TAIL
            else "priority"
        )
    if result.get("anchor_pairs") == SHORT_PAIRS:
        return "short"
    return "trace" if result.get("trace_plan") else result.get("anchor_tail")


def report_directory(
    sync_bench,
    stream_bench,
    mode_bench=False,
    iram_drain=False,
    blocks_bench=False,
    split_sixth=False,
    short_ninth=False,
    tail_plan=False,
    s31_rx_bench=False,
    c5_ready=False,
    c5_callback=False,
    latency=False,
    quiet=False,
    first=False,
    pair_target=None,
    retained=False,
    readback=False,
    radio_app=None,
    air_window=False,
    remote_snapshot=False,
    s31_reset_bench=False,
    s31_core_reset=False,
    short_blocks=False,
):
    if short_blocks:
        return OUT.with_name("iq-dual-s31-blocks")
    if s31_core_reset:
        return OUT.with_name("iq-dual-s31-core")
    if s31_reset_bench:
        return OUT.with_name("iq-dual-reset")
    if remote_snapshot:
        if not air_window or radio_app not in ("iq", "csi"):
            raise ValueError("Missing remote radio role")
        return OUT.with_name(
            "iq-dual-remote-" + ("bridge" if radio_app == "csi" else "leaf")
        )
    if radio_app:
        role = "bridge" if radio_app == "csi" else "read"
        return OUT.with_name(f"iq-dual-{'window' if air_window else 'air'}-{role}")
    if readback and retained:
        return OUT.with_name("iq-dual-bench-retained-read")
    if retained or tail_plan == "retained":
        return OUT.with_name("iq-dual-bench-retained")
    if first or tail_plan == "first":
        return OUT.with_name("iq-dual-bench-quiet" if quiet else "iq-dual-bench-first")
    if quiet or latency:
        # Preserve the C5/S31 pair manifests used by the mixed bench.
        # Old ILAT uses priority2, the quiet experiment uses IFIRST above.
        series = "quiet" if quiet else "latency"
        if pair_target == "s31" and not s31_rx_bench:
            return OUT.with_name(f"iq-dual-bench-{series}-s31-tx")
        if pair_target == "c5" and (quiet or tail_plan != "priority"):
            variant = report_directory(
                sync_bench,
                stream_bench,
                mode_bench,
                iram_drain,
                blocks_bench,
                split_sixth,
                short_ninth,
                tail_plan,
            )
            return variant.with_name(f"{variant.name}-c5-{series}")
        return OUT.with_name(f"iq-dual-bench-{series}")
    if s31_rx_bench:
        return OUT.with_name("iq-dual-bench-s31-rx")
    if c5_callback:
        return OUT.with_name("iq-dual-bench-c5-callback")
    if c5_ready:
        return OUT.with_name("iq-dual-bench-c5-ready")
    if tail_plan == "priority":
        return OUT.with_name("iq-dual-bench-priority2")
    if tail_plan == "priority1":
        return OUT.with_name("iq-dual-bench-priority")
    if tail_plan == "short":
        return OUT.with_name("iq-dual-bench-short")
    if tail_plan == "trace":
        return OUT.with_name("iq-dual-bench-trace")
    if tail_plan == "balance" or short_ninth == 8640:
        return OUT.with_name("iq-dual-bench-balance")
    if tail_plan == "guard" or short_ninth == 8448:
        return OUT.with_name("iq-dual-bench-guard")
    if tail_plan:
        return OUT.with_name("iq-dual-bench-tail")
    if short_ninth:
        return OUT.with_name("iq-dual-bench-ninth")
    if split_sixth:
        return OUT.with_name("iq-dual-bench-window")
    if blocks_bench:
        return OUT.with_name("iq-dual-blocks")
    if iram_drain:
        return OUT.with_name("iq-dual-bench-iram" if sync_bench else "iq-dual-iram")
    if mode_bench:
        return OUT.with_name("iq-dual-mode")
    if stream_bench:
        return OUT.with_name("iq-dual-stream")
    if sync_bench:
        return OUT.with_name("iq-dual-bench")
    return OUT


def check_pair(csi, iq):
    short_blocks = any(
        "short_blocks" in r
        or "short_sources" in r
        or iq_blocks_overlay.SHORT_MARKER in r["image"].get("commands", ())
        or iq_blocks_overlay.PLAN.name in r.get("blocks_sources", {})
        for r in (csi, iq)
    )
    core = any(
        "s31_core_reset" in r
        or "core_sources" in r
        or iq_build_s31_core.MARKER in r["image"].get("commands", ())
        for r in (csi, iq)
    )
    if short_blocks and not core:
        raise ValueError("S31 dual-length IQB1 requires core reset CSI")
    if core:
        iq_build_s31_core.check_pair(
            csi,
            iq,
            ROOT,
            MODE,
            COMMANDS,
            IQ_MARKERS["s31"],
            TABLE_SHA256,
            short_blocks=short_blocks,
        )
        for report in (csi, iq):
            check_config(report.get("configuration", {}), "s31", report["app"])
    reset = any(
        "s31_reset_bench" in r
        or "reset_sources" in r
        or any(
            m.startswith((iq_build_s31_reset.MARKER, "@SRESET "))
            for m in r["image"].get("commands", ())
        )
        for r in (csi, iq)
    )
    if reset:
        for app, report in (("csi", csi), ("iq", iq)):
            if (
                report.get("s31_reset_bench") is not True
                or report.get("target") != "s31"
                or report.get("app") != app
                or report.get("partition_sha256") != TABLE_SHA256
                or report.get("idf_commit") != iq_build.IDF
                or report.get("reset_sources")
                != iq_build_s31_reset.fingerprints(MODE, app)
                or tuple(report["image"].get("commands", ()))
                != COMMANDS + iq_build_s31_reset.markers(app)
                or set(report)
                - {
                    "target",
                    "app",
                    "idf_commit",
                    "configuration",
                    "partition_sha256",
                    "mode_sources",
                    "image",
                    "bootloader",
                    "work",
                    "hardware_tested",
                    "s31_reset_bench",
                    "reset_sources",
                }
            ):
                raise ValueError("Incompatible S31 reset bench pair")
            check_config(
                report.get("configuration", {}), "s31", app, s31_reset_bench=True
            )
    if any(
        "remote_snapshot" in r
        or "remote_sources" in r
        or any(
            s.startswith("CSI-LAB/REMOTE/") or "WSNAP " in s
            for s in r["image"].get("commands", ())
        )
        for r in (csi, iq)
    ):
        from .iq_remote_manifest import check_pair as remote_pair

        return remote_pair(csi, iq)
    radio = {}
    for report in (csi, iq):
        app = report["app"]
        commands = report["image"].get("commands", ())
        windowed = any(
            m.startswith("CSI-LAB/IW/") or "IHWINDOW " in m for m in commands
        )
        if "window_sources" in report or windowed:
            from . import iq_build_air_window as window

            if not (
                report.get("window_sources")
                and report.get("radio_group")
                and set(window.MARKERS[app]).issubset(commands)
            ):
                raise ValueError("Invalid windowed radio pair")
        if not (
            "radio_group" in report
            or "radio_sources" in report
            or any(m.startswith("CSI-LAB/IH/") or "IHPART " in m for m in commands)
        ):
            continue
        from . import iq_build_retained_radio

        group = report.get("radio_group")
        if (
            radio
            or report["target"] != "c5"
            or not report.get("radio_sources")
            or not isinstance(group, str)
            or len(group) != 32
            or set(group) - set("0123456789abcdef")
            or not set(iq_build_retained_radio.MARKERS[app]).issubset(commands)
            or (
                app == "iq"
                and (not iq.get("retained_bench") or "ERR IHGET" not in commands)
            )
            or (
                app == "csi"
                and (csi.get("mode_group") != group or iq.get("mode_group") != group)
            )
        ):
            raise ValueError("Invalid retained radio pair")
        radio = {"radio_app": app, "radio_group": group}
        if windowed:
            radio["air_window"] = True
    receiver = iq.get("s31_rx_bench") is True
    retained = iq.get("retained_bench") is True
    flags = [s in iq["image"].get("commands", ()) for s in RETAINED_MARKERS]
    if (
        (not retained and "ERR IHGET" in iq["image"].get("commands", ()))
        or ("retained_bench" in iq and not retained)
        or any(flag != retained for flag in flags)
        or ("iq_retained.h" in iq.get("bench_sources", {})) != retained
        or retained
        and (
            iq["target"] != "c5"
            or iq.get("trace_plan") is not True
            or iq.get("iram_drain") is not True
            or iq.get("priority_plan") is not True
            or iq.get("anchor_ninth_pairs") != 8640
            or "anchor_pairs" in iq
            or tuple(iq.get("anchor_tail", ())) != PRIORITY_TAIL
            or not iq.get("bench_sources", {}).get("iq_tx_wire.h")
            or not set(RETAINED_REQUIRED).issubset(iq["image"]["commands"])
            or NO_ANNOUNCE not in csi["image"].get("commands", ())
        )
    ):
        raise ValueError("Incompatible retained C5 sync pair")
    wire = iq.get("bench_sources", {}).get("iq_tx_wire.h")
    if receiver and (
        iq["target"] != "s31"
        or not wire
        or csi.get("bench_sources", {}).get("iq_tx_wire.h") != wire
        or set(iq["bench_sources"]) != set(iq_build_s31_rx.FILES)
        or iq_build_s31_rx.MARKER not in iq["image"]["commands"]
        or "anchor_pairs" in iq
    ):
        raise ValueError("Incompatible S31 sync pair")
    if iq["target"] == "s31" and not receiver and "bench_sources" in iq:
        raise ValueError("Unexpected S31 sync receiver")
    if (
        csi["app"] != "csi"
        or iq["app"] != "iq"
        or csi["image"]["offset"] != SLOTS["csi"]
        or iq["image"]["offset"] != SLOTS["iq"]
        or csi["image"]["elf_sha256"] == iq["image"]["elf_sha256"]
        or (
            ("bench_sources" in csi or "mode_group" in csi)
            and ("stream_sources" in iq or "blocks_sources" in iq)
        )
        or ("stream_sources" in iq and "blocks_sources" in iq)
        or (
            csi["target"] == "c5"
            and any(
                csi.get(k) != iq.get(k) for k in ("mode_group", "maintenance_sources")
            )
        )
        or (
            csi["target"] == "c5"
            and csi.get("bench_sources", {}).get("iq_tx_wire.h")
            != iq.get("bench_sources", {}).get("iq_tx_wire.h")
        )
        or any(
            csi[k] != iq[k]
            for k in ("target", "mode_sources", "partition_sha256", "idf_commit")
        )
    ):
        raise ValueError("Incompatible dual-slot applications")
    # IDF's standalone flash_args selects the first app slot even for an IQ
    # build. Do not package or execute it. A pair shares the CSI bootloader.
    return {
        "target": csi["target"],
        "partition_sha256": csi["partition_sha256"],
        "bootloader": csi["bootloader"],
        "hardware_tested": False,
        **({"s31_reset_bench": True} if reset else {}),
        **({"s31_core_reset": True} if core else {}),
        **({"short_blocks": True} if short_blocks else {}),
        **({"sync_bench": True} if "bench_sources" in csi else {}),
        **({"s31_rx_bench": True, "anchor_pairs": 179456} if receiver else {}),
        **({"iram_drain": True} if iq.get("iram_drain") else {}),
        **({"split_sixth": True} if iq.get("split_sixth") else {}),
        **({"trace_plan": True} if iq.get("trace_plan") else {}),
        **({"priority_plan": True} if iq.get("priority_plan") else {}),
        **({"retained_bench": True} if retained else {}),
        **radio,
        **({"anchor_pairs": iq["anchor_pairs"]} if "anchor_pairs" in iq else {}),
        **({"anchor_tail": iq["anchor_tail"]} if "anchor_tail" in iq else {}),
        **(
            {"anchor_ninth_pairs": iq["anchor_ninth_pairs"]}
            if "anchor_ninth_pairs" in iq
            else {}
        ),
        **({"stream_bench": True} if "stream_sources" in iq else {}),
        **({"blocks_bench": True} if "blocks_sources" in iq else {}),
        **(
            {"mode_bench": True, "mode_group": csi["mode_group"]}
            if "mode_group" in csi
            else {}
        ),
        "csi": csi["image"],
        "iq": iq["image"],
    }


def build(
    target,
    app,
    *,
    sync_bench=False,
    stream_bench=False,
    mode_bench=False,
    iram_drain=False,
    blocks_bench=False,
    split_sixth=False,
    short_ninth=False,
    tail_plan=False,
    s31_rx_bench=False,
    retained_radio=False,
    air_window=False,
    remote_snapshot=False,
    s31_reset_bench=False,
    s31_core_reset=False,
    short_blocks=False,
):
    if not os.getenv("IDF_PATH"):
        raise ValueError("Activate ESP-IDF v6.1 first")
    idf = Path(os.environ["IDF_PATH"])
    iq_build.check_idf(idf)
    TMP.mkdir(parents=True, exist_ok=True)
    prefix = report_directory(
        sync_bench,
        stream_bench,
        mode_bench,
        iram_drain,
        blocks_bench,
        split_sixth,
        short_ninth,
        tail_plan,
        s31_rx_bench,
        radio_app=app if retained_radio else None,
        air_window=air_window,
        remote_snapshot=remote_snapshot,
    ).name
    if s31_reset_bench:
        prefix = "iq-dual-reset-" + app + "-"
    if s31_core_reset:
        prefix = "iq-dual-s31-core-"
    if short_blocks:
        prefix = "iq-dual-s31-blocks-"
    run = Path(tempfile.mkdtemp(prefix=prefix, dir=TMP))
    cwd, flags = stage(
        run,
        target,
        app,
        sync_bench=sync_bench,
        stream_bench=stream_bench,
        mode_bench=mode_bench,
        iram_drain=iram_drain,
        blocks_bench=blocks_bench,
        split_sixth=split_sixth,
        short_ninth=short_ninth,
        tail_plan=tail_plan,
        s31_rx_bench=s31_rx_bench,
        retained_radio=retained_radio,
        air_window=air_window,
        remote_snapshot=remote_snapshot,
        s31_reset_bench=s31_reset_bench,
        s31_core_reset=s31_core_reset,
        short_blocks=short_blocks,
    )
    env = dict(
        os.environ,
        IDF_COMPONENT_MANAGER="0",
        IDF_SKIP_CHECK_SUBMODULES="1",
        PYTHONUTF8="1",
        IDF_PY_BUILD_JOBS="4",
        CMAKE_BUILD_PARALLEL_LEVEL="2",
        GIT_CEILING_DIRECTORIES=str(run),
        IDF_CCACHE_ENABLE=os.getenv("IDF_CCACHE_ENABLE", "0"),
        CCACHE_DIR=str(TMP / "iq-dual-cache"),
        CCACHE_BASEDIR=str(run),
    )
    command = [
        sys.executable,
        str(idf / "tools/idf.py"),
        "-B",
        str(run / "b"),
        "-DIDF_TARGET=esp32" + target,
        "-DSDKCONFIG_DEFAULTS=dual.defaults",
        *flags,
        "build",
    ]
    with (run / "build.log").open("wb") as log:
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        print(target, app, run, "PID", process.pid, flush=True)
        if process.wait():
            raise RuntimeError(f"Build failed: {run / 'build.log'}")
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("c5", "s31"))
    parser.add_argument("--app", choices=("csi", "iq"))
    bench = parser.add_mutually_exclusive_group()
    bench.add_argument("--sync-bench", action="store_true")
    bench.add_argument("--s31-rx-bench", action="store_true")
    bench.add_argument("--s31-reset-bench", action="store_true")
    bench.add_argument("--s31-core-reset", action="store_true")
    bench.add_argument("--stream-bench", action="store_true")
    bench.add_argument("--blocks-bench", action="store_true")
    bench.add_argument("--short-blocks", action="store_true")
    bench.add_argument("--mode-bench", action="store_true")
    parser.add_argument("--iram-drain", action="store_true")
    parser.add_argument("--retained-radio", action="store_true")
    parser.add_argument("--air-window", action="store_true")
    parser.add_argument("--remote-snapshot", action="store_true")
    trial = parser.add_mutually_exclusive_group()
    trial.add_argument("--split-sixth", action="store_true")
    trial.add_argument("--short-ninth", action="store_true")
    trial.add_argument("--tail-plan", action="store_true")
    trial.add_argument(
        "--guard-plan", dest="tail_plan", action="store_const", const="guard"
    )
    trial.add_argument(
        "--balance-plan", dest="tail_plan", action="store_const", const="balance"
    )
    trial.add_argument(
        "--trace-plan", dest="tail_plan", action="store_const", const="trace"
    )
    trial.add_argument(
        "--short-plan", dest="tail_plan", action="store_const", const="short"
    )
    trial.add_argument(
        "--priority-plan", dest="tail_plan", action="store_const", const="priority"
    )
    trial.add_argument(
        "--first-plan",
        dest="tail_plan",
        action="store_const",
        const="first",
        help="priority-plan with post-capture reconstruction diagnostics",
    )
    trial.add_argument(
        "--retained-plan",
        dest="tail_plan",
        action="store_const",
        const="retained",
        help="first-plan with post-capture retention until host release",
    )
    parser.add_argument("--inspect", nargs="+", type=Path, metavar="WORK_DIR")
    args = parser.parse_args()
    if args.inspect and (
        args.target
        or args.app
        or args.sync_bench
        or args.s31_rx_bench
        or args.s31_reset_bench
        or args.s31_core_reset
        or args.stream_bench
        or args.blocks_bench
        or args.short_blocks
        or args.mode_bench
        or args.iram_drain
        or args.split_sixth
        or args.short_ninth
        or args.tail_plan
        or args.retained_radio
        or args.air_window
        or args.remote_snapshot
    ):
        parser.error("--inspect accepts existing work directories only")
    if args.remote_snapshot and not args.air_window:
        parser.error("--remote-snapshot requires --air-window")
    if args.air_window and not args.retained_radio:
        parser.error("--air-window requires --retained-radio")
    if args.retained_radio and not (
        args.target == "c5"
        and (
            (args.app == "iq" and args.tail_plan == "retained")
            or (args.app == "csi" and args.mode_bench)
        )
    ):
        parser.error(
            "--retained-radio requires C5 retained IQ or an explicit C5 mode bridge"
        )
    if args.split_sixth and not (args.iram_drain and args.sync_bench):
        parser.error("--split-sixth requires --iram-drain --sync-bench")
    if args.short_ninth and not (args.iram_drain and args.sync_bench):
        parser.error("--short-ninth requires --iram-drain --sync-bench")
    if args.tail_plan and not (args.iram_drain and args.sync_bench):
        parser.error("Explicit tail requires --iram-drain --sync-bench")
    if args.iram_drain and ((args.target, args.app) != ("c5", "iq") or args.mode_bench):
        parser.error("--iram-drain requires --target c5 --app iq and a capture build")
    if args.stream_bench and (args.target, args.app) != ("s31", "iq"):
        parser.error("--stream-bench requires --target s31 --app iq")
    if args.s31_rx_bench and args.target != "s31":
        parser.error("--s31-rx-bench requires --target s31")
    if args.s31_reset_bench and args.target != "s31":
        parser.error("--s31-reset-bench requires --target s31")
    if args.s31_core_reset and (args.target, args.app) != ("s31", "csi"):
        parser.error("--s31-core-reset requires --target s31 --app csi")
    if args.blocks_bench and (args.target, args.app) != ("s31", "iq"):
        parser.error("--blocks-bench requires --target s31 --app iq")
    if args.short_blocks and (args.target, args.app) != ("s31", "iq"):
        parser.error("--short-blocks requires --target s31 --app iq")
    if (
        args.mode_bench
        and args.target != "c5"
        and (args.target, args.app) != ("s31", "csi")
    ):
        parser.error("--mode-bench requires --target c5 or --target s31 --app csi")
    if (
        args.sync_bench
        and args.target != "c5"
        and (args.target, args.app) != ("s31", "csi")
    ):
        parser.error("--sync-bench requires --target c5 or --target s31 --app csi")
    runs = args.inspect or (
        build(
            target,
            app,
            sync_bench=args.sync_bench,
            s31_rx_bench=args.s31_rx_bench,
            s31_reset_bench=args.s31_reset_bench,
            s31_core_reset=args.s31_core_reset,
            stream_bench=args.stream_bench,
            mode_bench=args.mode_bench,
            iram_drain=args.iram_drain,
            blocks_bench=args.blocks_bench,
            short_blocks=args.short_blocks,
            split_sixth=args.split_sixth,
            short_ninth=args.short_ninth,
            tail_plan=args.tail_plan,
            retained_radio=args.retained_radio,
            air_window=args.air_window,
            remote_snapshot=args.remote_snapshot,
        )
        for app in ([args.app] if args.app else ["csi", "iq"])
        for target in ([args.target] if args.target else ["s31", "c5"])
    )
    for_s31_core = bool(
        args.inspect
        and any(
            (run / "src/firmware/dual" / iq_build_s31_core.FILE).is_file()
            for run in args.inspect
        )
    )
    results = {}
    for_short_blocks = bool(
        args.inspect and any(iq_blocks_overlay.is_short_build(r) for r in args.inspect)
    )
    for run in runs:
        if for_short_blocks:
            result = report(run, for_short_blocks=True)
        else:
            result = report(run, for_s31_core=True) if for_s31_core else report(run)
        target = result["target"]
        results.setdefault(target, {})[result["app"]] = result
        if len(results[target]) == 2:
            pair = check_pair(**results[target])
            out = report_directory(
                pair.get("sync_bench"),
                pair.get("stream_bench"),
                pair.get("mode_bench"),
                pair.get("iram_drain"),
                pair.get("blocks_bench"),
                pair.get("split_sixth"),
                pair.get("anchor_ninth_pairs"),
                _tail_variant(pair),
                s31_rx_bench=pair.get("s31_rx_bench"),
                s31_reset_bench=pair.get("s31_reset_bench"),
                s31_core_reset=pair.get("s31_core_reset"),
                short_blocks=pair.get("short_blocks"),
                c5_ready=target == "c5"
                and _tail_variant(pair) == "priority"
                and "@IREADY " in pair["csi"]["commands"],
                c5_callback=target == "c5"
                and _tail_variant(pair) == "priority"
                and "@IPREPC " in pair["csi"]["commands"],
                latency="@ILAT " in pair["csi"]["commands"],
                quiet=NO_ANNOUNCE in pair["csi"]["commands"],
                first="@IFIRST 1 " in pair["iq"]["commands"],
                pair_target=target,
                retained=pair.get("retained_bench", False),
                readback="ERR IHGET" in pair["iq"]["commands"],
                radio_app=pair.get("radio_app"),
                air_window=pair.get("air_window", False),
                remote_snapshot=pair.get("remote_snapshot", False),
            )
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{target}-pair.json").write_text(
                json.dumps(pair, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            print(target, "dual slot static checks passed", flush=True)


if __name__ == "__main__":
    main()
