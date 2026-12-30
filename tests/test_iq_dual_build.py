"""Offline slot checks. Never read the actual lab credentials or start IDF."""

import hashlib
import json
import shutil
import struct
import subprocess

import pytest

from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_build_bench import MARKERS
from tools.acceptance.iq_build_mode import MARKERS as MODE_MARKERS


def _table():
    rows = (
        (1, 2, 0x9000, 0x6000, b"nvs"),
        (1, 1, 0xF000, 0x1000, b"phy_init"),
        (0, 16, 0x10000, 0x200000, b"csi"),
        (0, 17, 0x210000, 0x200000, b"iq"),
        (1, 0, 0x410000, 0x2000, b"otadata"),
        (1, 2, 0x412000, 0x6000, b"control"),
    )
    entries = b"".join(struct.pack("<HBBII16sI", 0x50AA, *row, 0) for row in rows)
    trailer = (
        b"\xeb\xeb"
        + b"\xff" * 14
        + hashlib.md5(entries, usedforsecurity=False).digest()
    )
    return (entries + trailer).ljust(3072, b"\xff")


def _config(target):
    return {
        "IDF_TARGET": "esp32" + target,
        "BOOTLOADER_APP_ROLLBACK_ENABLE": True,
        "BOOTLOADER_LOG_LEVEL": 0,
        "BOOTLOADER_OFFSET_IN_FLASH": 8192,
        "PARTITION_TABLE_CUSTOM": True,
        "PARTITION_TABLE_OFFSET": 32768,
        "ESPTOOLPY_FLASHSIZE": "16MB",
        "ESPTOOLPY_FLASHFREQ": "80m",
        "ESPTOOLPY_FLASHMODE": "dio",
        "ESP_WIFI_CSI_ENABLED": True,
        "SPIRAM": True,
        "ESP_CONSOLE_NONE": True,
        "ESP_DEFAULT_CPU_FREQ_MHZ": 240 if target == "c5" else 320,
        "SPIRAM_SPEED": 120 if target == "c5" else 250,
    }


def _image(
    target, app=None, skip=None, bench=False, stream=False, mode=False, blocks=False
):
    data = bytearray(208)
    data[0] = 0xE9
    data[2:4] = bytes.fromhex("024f")
    data[12] = dual.iq_build.CHIP_IDS[target]
    data[23] = 1
    if app:
        project = "csi_dual" if app == "csi" else dual.iq_build.TARGETS[target][1]
        data[32:36] = bytes.fromhex("3254cdab")
        data[80 : 80 + len(project)] = project.encode()
        data[144:148] = b"v6.1"
        data[176:208] = hashlib.sha256(app.encode()).digest()
        commands = dual.COMMANDS + (
            dual.IQ_MARKERS[target] if app == "iq" else ("@LAB ",)
        )
        if bench:
            commands += MARKERS[app]
        if stream:
            commands += dual.STREAM_MARKERS
        if blocks:
            commands += dual.BLOCKS_MARKERS
        if mode:
            if app == "iq":
                commands = dual.COMMANDS
            commands += MODE_MARKERS[app]
        data.extend(b"\x00".join(s.encode() for s in commands if s != skip))
    return bytes(data) + hashlib.sha256(data).digest()


@pytest.mark.parametrize("target", ["c5", "s31"])
@pytest.mark.parametrize("app", ["csi", "iq"])
def test_settings_require_rollback_and_preserve_both_slots(tmp_path, target, app):
    (tmp_path / "sdkconfig.defaults").write_text("CONFIG_ESP_CONSOLE_UART_DEFAULT=y\n")
    (tmp_path / ("sdkconfig.defaults.esp32" + target)).write_text(
        "CONFIG_ESPTOOLPY_FLASHSIZE_2MB=y\nCONFIG_PARTITION_TABLE_SINGLE_APP=y\n"
        "CONFIG_BOOTLOADER_LOG_LEVEL_INFO=y\n"
    )
    text = dual.defaults(tmp_path, target, app)
    assert "2MB" not in text and "SINGLE_APP" not in text
    assert "CONFIG_PARTITION_TABLE_CUSTOM=y" in text
    assert "CONFIG_BOOTLOADER_LOG_LEVEL_NONE=y" in text
    assert "CONFIG_BOOTLOADER_LOG_LEVEL_INFO" not in text
    assert "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y" in text
    assert ("CONFIG_ESP_CONSOLE_UART_DEFAULT" in text) == (
        app != "iq" or target != "c5"
    )
    config = _config(target)
    dual.check_config(config, target, app)
    dual.check_config(config, target)
    config["BOOTLOADER_APP_ROLLBACK_ENABLE"] = False
    with pytest.raises(ValueError, match="ROLLBACK"):
        dual.check_config(config, target, app)
    info = dual.check_image(_image(target, app), target, app)
    assert info["offset"] == (0x10000 if app == "csi" else 0x210000)
    with pytest.raises(ValueError, match="markers"):
        dual.check_image(_image(target, app, skip="MCOMMIT"), target, app)
    with pytest.raises(ValueError, match="digest"):
        dual.check_image(_image(target, app)[:-1], target, app)


def test_pair_cannot_mix_chips_or_controller_revisions():
    common = {
        "target": "c5",
        "mode_sources": {"lab_mode.c": "a"},
        "partition_sha256": dual.TABLE_SHA256,
        "idf_commit": dual.iq_build.IDF,
        "bootloader": dual.check_image(_image("c5"), "c5"),
    }
    csi = dict(
        common, app="csi", image=dual.check_image(_image("c5", "csi"), "c5", "csi")
    )
    iq = dict(common, app="iq", image=dual.check_image(_image("c5", "iq"), "c5", "iq"))
    assert dual.check_pair(csi, iq)["hardware_tested"] is False
    for key in ("mode_sources", "partition_sha256", "target", "idf_commit"):
        with pytest.raises(ValueError, match="Incompatible"):
            dual.check_pair(csi, {**iq, key: "changed"})
    with pytest.raises(ValueError, match="Incompatible"):
        dual.check_pair(csi, csi)


@pytest.mark.parametrize("freq", [2412, 2437, 2462, 5785])
def test_c5_requires_all_frequency_commands(freq):
    with pytest.raises(ValueError, match=f"FREQ {freq}"):
        dual.check_image(_image("c5", "iq", skip=f"FREQ {freq}"), "c5", "iq")


def test_csi_build_report_contains_no_sources_or_binary(tmp_path, monkeypatch):
    root = tmp_path / "project"
    tmp = root / "tmp"
    mode = root / "firmware/dual"
    output = root / "output"
    monkeypatch.setattr(dual, "ROOT", root)
    monkeypatch.setattr(dual, "TMP", tmp)
    monkeypatch.setattr(dual, "MODE", mode)
    monkeypatch.setattr(dual, "OUT", output)
    monkeypatch.setattr(dual.iq_build, "check_idf", lambda _: None)
    (root / "main").mkdir(parents=True)
    mode.mkdir(parents=True)
    for name in ("partitions.csv", "lab_mode.c", "lab_mode.h"):
        (mode / name).write_text("example")
    for name in ("CMakeLists.txt", "sdkconfig.defaults", "sdkconfig.defaults.esp32c5"):
        (root / name).write_text("example")
    for name in dual.CSI_SOURCES:
        (root / "main" / name).write_text(
            "local-private-key" if name in dual.KEYS else "placeholder"
        )
    run = tmp / "iq-dual-test"
    cwd, flags = dual.stage(run, "c5", "csi")
    assert "-DLAB_DUAL_MODE=ON" in flags
    b = run / "b"
    for folder in (b, b / "bootloader"):
        (folder / "config").mkdir(parents=True)
        (folder / "config/sdkconfig.json").write_text(json.dumps(_config("c5")))
    (b / "bootloader/bootloader.bin").write_bytes(_image("c5"))
    (b / "partition_table").mkdir()
    table = b / "partition_table/partition-table.bin"
    table.write_bytes(_table())
    (b / "project_description.json").write_text(
        json.dumps(
            {
                "target": "esp32c5",
                "project_name": "csi_dual",
                "app_bin": "csi_dual.bin",
                "project_path": str(cwd),
                "idf_path": "mock",
            }
        )
    )
    (b / "csi_dual.bin").write_bytes(_image("c5", "csi"))
    dual.report(run)
    assert len(list(output.iterdir())) == 1
    assert "local-private-key" not in next(output.glob("*.json")).read_text()
    table.write_bytes(_table()[:-1])
    with pytest.raises(ValueError, match="partition table"):
        dual.report(run)


@pytest.mark.parametrize("app", ("csi", "iq"))
def test_bench_requires_c5_receiver_and_explicit_approval(tmp_path, app):
    with pytest.raises(ValueError, match="requires C5"):
        dual.stage(tmp_path, "s31", "iq", sync_bench=True)
    image = _image("c5", app, bench=True)
    with pytest.raises(ValueError, match="Unexpected bench"):
        dual.check_image(image, "c5", app)
    with pytest.raises(ValueError, match="markers"):
        dual.check_image(_image("c5", app), "c5", app, sync_bench=True)
    assert dual.check_image(image, "c5", app, sync_bench=True)["sha256"]
    if app == "csi":
        assert dual.check_image(
            _image("s31", app, bench=True), "s31", app, sync_bench=True
        )


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_transmitter_readiness_requires_a_real_marker(target):
    image = _image(target, "csi", bench=True)
    old = dual.check_image(image, target, "csi", sync_bench=True)
    assert "@IREADY " not in old["commands"]
    payload = image[:-32] + b"@IREADY %s"
    new = dual.check_image(
        payload + hashlib.sha256(payload).digest(), target, "csi", sync_bench=True
    )
    assert "@IREADY " in new["commands"]
    assert "@IPREPC " not in new["commands"]
    payload += b"@IPREPC %u"
    updated = dual.check_image(
        payload + hashlib.sha256(payload).digest(), target, "csi", sync_bench=True
    )
    assert {"@IPREP ", "@IPREPC ", "@IREADY "}.issubset(updated["commands"])
    assert "@ILAT " not in updated["commands"]
    payload += b"@ILAT %u"
    latency = dual.check_image(
        payload + hashlib.sha256(payload).digest(), target, "csi", sync_bench=True
    )
    assert "@ILAT " in latency["commands"]
    assert (
        dual.report_directory(
            True, False, s31_rx_bench=target == "s31", c5_callback=True, latency=True
        ).name
        == "iq-dual-bench-latency"
    )
    assert (
        dual.report_directory(
            True, False, tail_plan="priority", c5_ready=True, c5_callback=True
        ).name
        == "iq-dual-bench-c5-callback"
    )
    assert (
        dual.report_directory(True, False, tail_plan="priority", c5_ready=True).name
        == "iq-dual-bench-c5-ready"
    )
    assert (
        dual.report_directory(True, False, tail_plan="priority").name
        == "iq-dual-bench-priority2"
    )


def test_iq_bench_prepares_before_arming_and_preserves_hot_loop(tmp_path):
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires private locally sealed IQ source bundle")
    plain, flags = dual.stage(tmp_path / "base", "c5", "iq")
    assert not (plain / "main/iq_rx_bench.h").exists()
    assert "-DLAB_IQ_SYNC_BENCH=ON" not in flags
    app, flags = dual.stage(tmp_path / "bench", "c5", "iq", sync_bench=True)
    assert "-DLAB_IQ_SYNC_BENCH=ON" in flags
    receiver = (app / "main/families/c5_c6_c61/receiver.c").read_text(encoding="utf-8")
    startup = receiver.split("void app_main(void)", 1)[1].split("lab_mode_init();", 1)[
        0
    ]
    assert "WIFI_MODE_STA" in startup and "esp_wifi_set_channel(11," in startup
    assert "prepare_rx();" not in startup and "promiscuous" not in startup
    assert "bench.consumed = true;" in receiver
    tree = tmp_path / "bench/src/espsoup_iq8"
    original = tmp_path / "base/src/espsoup_iq8"
    for filename in ("iq8_pingpong.S", "iq8_chain.h", "iq8_reverse.h"):
        assert (tree / filename).read_bytes() == (original / filename).read_bytes()
    probe = (tree / "iq8_probe.h").read_text(encoding="utf-8")
    markers = [
        "bitscrambler_loopback_create(",
        "bench_take()",
        "prepare_rx();",
        "bench_wait()",
        "dump_arm(",
        "bench_gate()",
        "iq8_run_on_rtc_stack(",
        "bench_result()",
        "IQ8CHAIN %u",
        "bench_cleanup:",
        "free(allocated_jobs);",
    ]
    offsets = [probe.index(s) for s in markers]
    assert offsets == sorted(offsets)
    assert "dump_halt(iq8_reverse_state.owner)" in probe


def test_stream_requires_pinned_s31_eth_and_isolated_dispatch(tmp_path):
    with pytest.raises(ValueError, match="dedicated S31 IQ"):
        dual.stage(tmp_path, "c5", "iq", stream_bench=True)
    stream = _image("s31", "iq", stream=True)
    with pytest.raises(ValueError, match="Unexpected stream"):
        dual.check_image(stream, "s31", "iq")
    with pytest.raises(ValueError, match="STINFO"):
        dual.check_image(_image("s31", "iq"), "s31", "iq", stream_bench=True)
    dual.check_image(stream, "s31", "iq", stream_bench=True)
    cfg = dict(_config("s31"), **dual.STREAM_CONFIG)
    dual.check_config(cfg, "s31", "iq", stream_bench=True)
    for key in dual.STREAM_CONFIG:
        bad = {**cfg, key: None}
        with pytest.raises(ValueError, match=key):
            dual.check_config(bad, "s31", "iq", stream_bench=True)


def test_blocks_keeps_snapshot_and_requires_explicit_s31_bench(tmp_path):
    img = _image("s31", "iq", blocks=True)
    assert dual.check_image(img, "s31", "iq", blocks_bench=True)
    with pytest.raises(ValueError, match="Unexpected blocks"):
        dual.check_image(img, "s31", "iq")
    for marker in (*dual.BLOCKS_MARKERS, *dual.IQ_MARKERS["s31"]):
        with pytest.raises(ValueError, match="markers missing"):
            dual.check_image(
                _image("s31", "iq", skip=marker, blocks=True),
                "s31",
                "iq",
                blocks_bench=True,
            )
    for target, app in (("s31", "csi"), ("c5", "iq"), ("c5", "csi")):
        with pytest.raises(ValueError, match="dedicated"):
            dual.stage(tmp_path, target, app, blocks_bench=True)
    for variant in ("stream_bench", "sync_bench", "mode_bench"):
        with pytest.raises(ValueError, match="dedicated"):
            dual.stage(tmp_path, "s31", "iq", blocks_bench=True, **{variant: True})
    assert (
        dual.report_directory(False, False, blocks_bench=True).name == "iq-dual-blocks"
    )


@pytest.mark.parametrize("target,app", (("c5", "csi"), ("s31", "csi"), ("c5", "iq")))
def test_mode_bench_marker_and_authority_isolation(tmp_path, target, app):
    mode = _image(target, app, mode=True)
    dual.check_image(mode, target, app, mode_bench=True)
    with pytest.raises(ValueError, match="Unexpected maintenance"):
        dual.check_image(mode, target, app)
    with pytest.raises(ValueError, match="ADC dispatcher|command markers missing"):
        dual.check_image(_image(target, app), target, app, mode_bench=True)
    for flags in ({"sync_bench": True}, {"stream_bench": True}, {"iram_drain": True}):
        with pytest.raises(ValueError):
            dual.stage(tmp_path, target, app, mode_bench=True, **flags)
    csi = {
        "app": "csi",
        "target": "c5",
        "image": {"offset": dual.SLOTS["csi"], "elf_sha256": "a"},
    }
    iq = {
        "app": "iq",
        "target": "c5",
        "image": {"offset": dual.SLOTS["iq"], "elf_sha256": "b"},
    }
    with pytest.raises(ValueError, match="Incompatible"):
        dual.check_pair(dict(csi, mode_group="alpha"), dict(iq, mode_group="beta"))


def test_iram_drain_is_a_single_declaration_change_and_separate_manifest(tmp_path):
    from tools.acceptance.iq_build_bench import apply_iram_drain

    for target, app in (("s31", "iq"), ("c5", "csi")):
        with pytest.raises(ValueError, match="IRAM"):
            dual.stage(tmp_path, target, app, iram_drain=True)
    chain = tmp_path / "espsoup_iq8/iq8_chain.h"
    chain.parent.mkdir()
    source = "static IQ8_CAPTURE_HOT bool iq8_chain_drain(void) {return true;}\n"
    chain.write_text(source)
    apply_iram_drain(tmp_path)
    assert chain.read_text() == source.replace(
        "IQ8_CAPTURE_HOT", "IRAM_ATTR __attribute__((noinline))"
    )
    with pytest.raises(ValueError):
        apply_iram_drain(tmp_path)
    for bench in (False, True):
        assert dual.report_directory(bench, False) != dual.report_directory(
            bench, False, iram_drain=True
        )


def test_short_plan_requires_verified_synchronous_short_image(tmp_path):
    assert dual.SHORT_PAIRS == 163840 and dual.SHORT_PAIRS / 20 == 8192
    assert dual.SHORT_TAIL == (7552, 6784, 6080, 5440, 4864, 4288, 3776)
    data = dual.SHORT_MARKER.encode() + b"\0" + struct.pack("<7I", *dual.SHORT_TAIL)
    record = {
        "anchor_pairs": 163840,
        "anchor_ninth_pairs": 8640,
        "anchor_tail": dual.SHORT_TAIL,
    }
    dual.check_short_plan(record, data)
    assert dual._tail_variant(record) == "short"
    for bad, blob in (
        ({}, data),
        (record, b""),
        (record, data[:-1]),
        ({**record, "anchor_pairs": 179456}, data),
        ({**record, "trace_plan": True}, data),
        ({**record, "anchor_tail": dual.SHORT_TAIL[:-1]}, data),
    ):
        with pytest.raises(ValueError, match="IARM"):
            dual.check_short_plan(bad, blob)
    with pytest.raises(ValueError, match="unsplit"):
        dual.stage(tmp_path, "c5", "iq", tail_plan="short", sync_bench=True)
    with pytest.raises(ValueError, match="C5 IQ"):
        dual.stage(
            tmp_path, "s31", "iq", tail_plan="short", sync_bench=True, iram_drain=True
        )


def test_anchor_schedule_variants_cover_full_capture(tmp_path):
    from tools.acceptance.iq_build_bench import ANCHOR_TAIL, BALANCE_TAIL, GUARD_TAIL

    for flags in (
        {},
        {"iram_drain": True},
        {"sync_bench": True},
        {"sync_bench": True, "iram_drain": True, "split_sixth": True},
    ):
        with pytest.raises(ValueError, match="unsplit"):
            dual.stage(tmp_path, "c5", "iq", short_ninth=True, **flags)
        with pytest.raises(ValueError, match="unsplit"):
            dual.stage(tmp_path, "c5", "iq", tail_plan=True, **flags)
    with pytest.raises(ValueError, match="unsplit"):
        dual.stage(
            tmp_path,
            "c5",
            "iq",
            sync_bench=True,
            iram_drain=True,
            tail_plan=True,
            short_ninth=True,
        )
    cc = shutil.which("gcc")
    if not cc or not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires host C compiler and sealed source bundle")
    flags = {"sync_bench": True, "iram_drain": True}
    a, _ = dual.stage(tmp_path / "before", "c5", "iq", **flags)
    b, _ = dual.stage(tmp_path / "after", "c5", "iq", short_ninth=True, **flags)
    receiver = "main/families/c5_c6_c61/receiver.c"
    original = (a / receiver).read_bytes()
    expected = original.replace(
        b"8576, 179456, 1797, 7424, NULL);", b"8320, 179456, 1797, 7424, NULL);", 1
    )
    assert expected != original and (b / receiver).read_bytes() == expected
    arrays = []
    for plan, suffix, ninth, tail in (
        (True, "tail", 8320, ANCHOR_TAIL),
        ("guard", "guard", 8448, GUARD_TAIL),
        ("balance", "balance", 8640, BALANCE_TAIL),
        ("short", "short", 8640, BALANCE_TAIL[:7]),
    ):
        app, _ = dual.stage(tmp_path / suffix, "c5", "iq", tail_plan=plan, **flags)
        code = (app / receiver).read_text(encoding="utf-8")
        arr = (
            "static const unsigned anchor_tail[] = {" + ", ".join(map(str, tail)) + "};"
        )
        assert code.count(arr) == 1
        pairs = 163840 if plan == "short" else 179456
        assert f"{ninth}, {pairs}, 1797, {tail[0]}, anchor_tail);" in code
        assert (dual.SHORT_MARKER in code) == (plan == "short")
        assert code.count("8576, 179456, 1797, 7424, NULL);") == 1
        assert "IQ8CHAINLONG 179456 1797 8576 7424" in code
        assert (
            dual.report_directory(True, False, tail_plan=plan).name
            == "iq-dual-bench-" + suffix
        )
        arrays.append(
            arr if plan is True else arr.replace("anchor_tail", suffix + "_tail")
        )
    (tmp_path / "tail.h").write_text("\n".join(arrays), encoding="utf-8")
    src = tmp_path / "after/src/espsoup_iq8"
    tuned_src = tmp_path / "tail/src/espsoup_iq8"
    guard_src = tmp_path / "guard/src/espsoup_iq8"
    balanced_src = tmp_path / "balance/src/espsoup_iq8"
    short_src = tmp_path / "short/src/espsoup_iq8"
    for name in ("iq8_chain.h", "iq8_reverse.h", "iq8_pingpong.S"):
        assert (balanced_src / name).read_bytes() == (guard_src / name).read_bytes()
        assert (balanced_src / name).read_bytes() == (short_src / name).read_bytes()
    with_table = (balanced_src / "iq8_probe.h").read_text(encoding="utf-8")
    assert (short_src / "iq8_probe.h").read_text(
        encoding="utf-8"
    ) == with_table.replace(
        "if (exact_tail && jobs_count == 16)", "if (exact_tail && jobs_count == 7)"
    ).replace("anchor_jobs[16];", "anchor_jobs[7];")
    begin = with_table.index("    if (exact_tail && jobs_count == 16) {")
    end = with_table.index("    }\n", begin) + 6
    assert "static DRAM_ATTR iq8_chain_job_t anchor_jobs[16];" in with_table[begin:end]
    assert with_table[:begin] + with_table[end:] == (
        guard_src / "iq8_probe.h"
    ).read_text(encoding="utf-8")
    relocated = (tuned_src / "iq8_chain.h").read_bytes()
    for old, func in (
        (b"static ", b"unsigned iq8_chain_mount_rx("),
        (b"static IQ8_CAPTURE_HOT ", b"unsigned iq8_chain_mount_span("),
        (b"static IQ8_CAPTURE_HOT ", b"void iq8_chain_run("),
    ):
        assert old + func in relocated
        relocated = relocated.replace(
            old + func, b"static IRAM_ATTR __attribute__((noinline)) " + func
        )
    assert (guard_src / "iq8_chain.h").read_bytes() == relocated
    for name in ("iq8_probe.h", "iq8_pingpong.S", "iq8_reverse.h"):
        assert (guard_src / name).read_bytes() == (tuned_src / name).read_bytes()
    for name, decl in (
        ("iq8_reverse.h", b"unsigned iq8_reverse_mount("),
        ("iq8_chain.h", b"bool iq8_chain_prepare_dma("),
    ):
        before = (src / name).read_bytes()
        relocated = before.replace(
            b"static IQ8_CAPTURE_HOT " + decl,
            b"static IRAM_ATTR __attribute__((noinline)) " + decl,
        )
        assert before != relocated and (tuned_src / name).read_bytes() == relocated
    for name in ("iq8_probe.h", "iq8_pingpong.S"):
        assert (src / name).read_bytes() == (tuned_src / name).read_bytes()
    for name in ("iq8_chain.h", "iq8_probe.h", "iq8_reverse.h", "iq8_pingpong.S"):
        assert (src / name).read_bytes() == (
            tmp_path / "before/src/espsoup_iq8" / name
        ).read_bytes()
    probe = (src / "iq8_probe.h").read_text(encoding="utf-8")
    start = probe.index(
        "        while (start < count && jobs_count < IQ8_CHAIN_LONG_JOBS)"
    )
    (tmp_path / "plan.inc").write_text(
        probe[start : probe.index("        if (start != count)", start)]
    )
    source = tmp_path / "schedule.c"
    source.write_text(
        r"""
#include <assert.h>
#include <stddef.h>
#define IQ8_CHAIN_LONG_JOBS 48u
#define IQ8_CHAIN_EXTRA_MARGIN 64u
#define IQ8_CHAIN_WIDE_MARGIN 128u
typedef struct { unsigned target, length; } iq8_chain_job_t;
#include "tail.h"
static unsigned plan(unsigned ninth, unsigned first_tail_pairs, const unsigned *exact_tail) {
    const unsigned count=exact_tail==short_tail ? 163840 : 179456, options=1797, mode=options&7u;
    unsigned start=116416+ninth, previous=ninth, jobs_count=0;
    iq8_chain_job_t jobs[IQ8_CHAIN_LONG_JOBS];
#include "plan.inc"
    unsigned end=116416+ninth;
    for(unsigned i=0;i<jobs_count;i++){
        assert(jobs[i].target==end && jobs[i].length && !(jobs[i].length%64));
        unsigned words=jobs[i].length+32;
        unsigned first=16384-(end%16384); if(first>words)first=words;
        unsigned nodes=(first+1007)/1008+(words-first+1007)/1008;
        assert(nodes<=12 && (words*2+4063)/4064<=6);
        end+=jobs[i].length;
    }
    if(exact_tail==short_tail){
        assert(jobs_count==7 && jobs[0].target==125056);
        for(unsigned i=0;i<7;i++)assert(jobs[i].length==balance_tail[i]);
        assert(jobs[6].target==160064 && jobs[6].length==3776);
    }else if(exact_tail==balance_tail){
        assert(jobs_count==16 && jobs[0].target==125056);
        assert(jobs[7].target==163840 && jobs[7].length==3264);
        assert(jobs[6].length-jobs[7].length==512);
        assert(jobs[8].length-jobs[9].length==512);
        assert(jobs[15].target==179072 && jobs[15].length==384);
    }else if(exact_tail==guard_tail){
        assert(jobs_count==16 && jobs[0].target==124864);
        assert(jobs[3].target==145088 && jobs[2].length-jobs[3].length==640);
        assert(jobs[9].target==169536 && jobs[9].length==2432);
        assert(jobs[8].length-jobs[9].length==448);
        assert(jobs[15].target==179008 && jobs[15].length==448);
    }else if(exact_tail){
        assert(jobs_count==16 && jobs[0].target==124736);
        assert(jobs[9].target==169600 && jobs[9].length==2432);
        assert(jobs[8].length-jobs[9].length==512);
        assert(jobs[15].target==179072 && jobs[15].length==384);
    }else if(ninth==8320 && first_tail_pairs==7424){
        assert(jobs_count==17 && jobs[16].length==128);
        assert(jobs[0].target==124736);
    }
    return end;
}
int main(void){
    assert(plan(8576,7424,NULL)==179456);
    assert(plan(8320,7424,NULL)==179456);
    assert(plan(8320,7232,NULL)==177600);
    assert(plan(8320,7168,NULL)==177536);
    assert(plan(8320,7424,anchor_tail)==179456);
    assert(plan(8448,7488,guard_tail)==179456);
    assert(plan(8640,7552,balance_tail)==179456);
    assert(plan(8640,7552,short_tail)==163840);
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "schedule.exe"
    subprocess.run([cc, "-std=c11", source, "-o", binary], check=True)
    subprocess.run([binary], check=True, timeout=10)


def test_exact_tail_dma_mount_and_edge_bounds(tmp_path):
    """Exercise the real chain constructors for every aligned ring offset."""
    from tools.acceptance.iq_build_bench import TAIL_PLANS

    cc = shutil.which("gcc")
    if not cc or not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires host C compiler and sealed source bundle")
    dual.stage(
        tmp_path, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan="balance"
    )

    def part(name, first, last):
        text = (tmp_path / "src/espsoup_iq8" / name).read_text(encoding="utf-8")
        begin = text.index(first)
        return text[begin : text.index(last, begin)]

    (tmp_path / "mount.inc").write_text(
        part("iq8_reverse.h", "typedef struct iq8_dma_desc {", "/* GDMA only")
        + part(
            "iq8_reverse.h",
            "static IRAM_ATTR __attribute__((noinline)) unsigned iq8_reverse_mount(",
            "void __attribute__((used, noinline))",
        )
        + part(
            "iq8_chain.h",
            "static IRAM_ATTR __attribute__((noinline)) unsigned iq8_chain_mount_rx(",
            "static inline unsigned iq8_chain_cycle_limit(",
        ),
        encoding="utf-8",
    )
    calls = "\n".join(
        f"check({ninth}, {len(lengths)}, (const unsigned[]){{{', '.join(map(str, lengths))}}});"
        for ninth, lengths in TAIL_PLANS.values()
    )
    source = tmp_path / "mount.c"
    source.write_text(
        r"""
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <assert.h>
#define IRAM_ATTR
#define HALF_WORDS 16384u
#include "mount.inc"
static uint32_t bank[HALF_WORDS];
static uint16_t dst[HALF_WORDS];
static void mount(unsigned slot, unsigned words) {
    iq8_dma_desc_t in[20], out[10];
    unsigned tx=iq8_chain_mount_span(in,bank,slot,words);
    unsigned rx=iq8_chain_mount_rx(out,dst,words*2,NULL,0);
    assert(tx && tx<=12 && rx && rx<=6);
    unsigned done=0;
    for(unsigned i=0;i<tx;i++){
        unsigned n=in[i].control&4095u, pos=(slot+done)%HALF_WORDS;
        assert(n && n<=4032 && !(n%16) && n==((in[i].control>>12)&4095u));
        assert(in[i].buffer==(uint8_t*)(bank+pos) && pos+n/4<=HALF_WORDS);
        assert(!!(in[i].control&(1u<<30))==(i+1==tx));
        assert(in[i].next==(i+1==tx?NULL:in+i+1));
        done+=n/4;
    }
    assert(done==words);
    done=0;
    for(unsigned i=0;i<rx;i++){
        unsigned n=out[i].control&4095u;
        assert(n && n<=4064 && !(n%32));
        assert(out[i].buffer==(uint8_t*)(dst+done));
        assert(out[i].next==(i+1==rx?NULL:out+i+1));
        done+=n/2;
    }
    assert(done==words);
}
static void check(unsigned ninth,unsigned count,const unsigned *jobs){
    unsigned pos=116416+ninth;
    for(unsigned i=0;i<count;i++){
        for(unsigned slot=0;slot<HALF_WORDS;slot+=64) mount(slot,jobs[i]+32);
        for(unsigned lo=0;lo<(i?32:64);lo++) for(unsigned hi=0;hi<(i+1==count?1:32);hi++){
            unsigned start=pos+lo, end=pos+jobs[i]+hi;
            assert(start<end && end<=pos+jobs[i]+32 && end-start<=HALF_WORDS);
        }
        pos+=jobs[i];
    }
    assert(pos==(count==7?163840:179456));
}
int main(void){
"""
        + calls
        + "\n}\n",
        encoding="utf-8",
    )
    binary = tmp_path / "mount.exe"
    subprocess.run([cc, "-std=c11", source, "-o", binary], check=True)
    subprocess.run([binary], check=True, timeout=10)


def test_split_sixth_byte_coverage_and_signature_match(tmp_path):
    """Exercise the actual upstream mount and checksum paths on host memory."""
    from tools.acceptance.iq_build_bench import apply_split_sixth

    for flags in ({}, {"iram_drain": True}, {"sync_bench": True}):
        with pytest.raises(ValueError, match="requires C5 IRAM"):
            dual.stage(tmp_path, "c5", "iq", split_sixth=True, **flags)
    cc = shutil.which("gcc")
    bundle = dual.iq_build.OUT / "sources.zip"
    if not cc or not bundle.is_file():
        pytest.skip("Requires host C compiler and sealed source bundle")
    tree = tmp_path / "src"
    dual.iq_build.restore(bundle, tree)
    chain = tree / "espsoup_iq8/iq8_chain.h"
    original = chain.read_text(encoding="utf-8")
    apply_split_sixth(tree)
    changed = chain.read_text(encoding="utf-8")
    reverse = (chain.parent / "iq8_reverse.h").read_text(encoding="utf-8")

    def snippet(text, start, finish):
        begin = text.index(start)
        return text[begin : text.index(finish, begin)]

    assert (
        original.split(
            "        unsigned tx_nodes = iq8_reverse_mount(IQ8_CHAIN_FOURTH_TX"
        )[0]
        == changed.split("        // The authorized 8640-pair spill")[0]
    )
    assert (
        original.split("unsigned rx_nodes = iq8_reverse_mount(IQ8_CHAIN_FOURTH_RX")[1]
        == changed.split("unsigned rx_nodes = iq8_reverse_mount(IQ8_CHAIN_FOURTH_RX")[1]
    )
    snippet_header = (
        snippet(reverse, "typedef struct iq8_dma_desc {", "/* GDMA only")
        + snippet(
            reverse,
            "static IQ8_CAPTURE_HOT unsigned iq8_reverse_mount(",
            "void __attribute__((used, noinline))",
        )
        + snippet(
            changed,
            "static uint32_t iq8_chain_clear(",
            "static unsigned iq8_chain_stage(",
        )
    )
    (tmp_path / "mount.h").write_text(snippet_header, encoding="utf-8")
    (tmp_path / "split.inc").write_text(
        snippet(
            changed,
            "        enum { IQ8_HANDOFF_HEAD",
            "        unsigned rx_nodes = iq8_reverse_mount(IQ8_CHAIN_FOURTH_RX",
        ),
        encoding="utf-8",
    )
    source = tmp_path / "test.c"
    source.write_text(
        r"""
#include <stdint.h>
#include <stdbool.h>
#include <assert.h>
#include <string.h>
#define IQ8_CAPTURE_HOT
#define SENTINEL 0xa5a0055au
#define IQ8_CHAIN_NINTH_MAX 9216u
#define IQ8_CHAIN_FOURTH_TX_SLOTS 12
#define HALF_WORDS 16384u
#include "mount.h"
static uint32_t DUMP_BUF[HALF_WORDS],original[HALF_WORDS];
static iq8_dma_desc_t IQ8_CHAIN_FOURTH_TX[12];
static int mount(unsigned slot,unsigned words){
#include "split.inc"
    return (int)tx_nodes;
stop:
    return -1;
}
int main(void){
    const unsigned slot=116416u%HALF_WORDS,words=8640;
    assert(mount(slot,words+1)==-1 && mount(8192,words)==-1);
    assert(mount(slot,words)==10);
    for(unsigned i=0;i<HALF_WORDS;i++)DUMP_BUF[i]=i%97?i*0x10017u:SENTINEL;
    memcpy(original,DUMP_BUF,sizeof(original));
    unsigned before=0,after=0,cursor=slot;
    uint32_t expected=iq8_chain_clear(original,slot,slot+words,&before),actual=0;
    for(unsigned i=0;i<10;i++){
        iq8_dma_desc_t *d=&IQ8_CHAIN_FOURTH_TX[i];
        unsigned n=i==0?256:i==9?320:1008;
        assert((d->control>>31)==1);
        assert((d->control&4095u)==4*n && ((d->control>>12)&4095u)==4*n);
        assert((d->control>>30&1)==(i==9));
        assert(d->next==(i==9?NULL:d+1));
        assert(d->buffer==(uint8_t*)(DUMP_BUF+cursor));
        actual+=iq8_chain_clear(DUMP_BUF,cursor,cursor+n,&after);
        cursor+=n;
    }
    assert(cursor==slot+words && !memcmp(original,DUMP_BUF,sizeof(original)));
    assert(before>0 && before==after && actual==expected);
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "split.exe"
    subprocess.run([cc, "-std=c11", source, "-o", binary], check=True)
    subprocess.run([binary], check=True, timeout=10)


def test_bench_arm_and_one_shot_latch_in_host_c(tmp_path):
    cc = shutil.which("gcc")
    if not cc:
        pytest.skip("No host compiler")
    (tmp_path / "esp_now.h").write_text("")
    source = tmp_path / "mock.c"
    source.write_text(
        r"""
#define _POSIX_C_SOURCE 200809L
#define LAB_IQ_SYNC_BENCH 1
#define CONFIG_IDF_TARGET_ESP32C5 1
#define CONFIG_FREERTOS_UNICORE 1
#include <assert.h>
#include <stdio.h>
#include <inttypes.h>
#include "iq_tx_wire.h"
typedef int wifi_second_chan_t, esp_err_t, TaskHandle_t;
typedef struct { unsigned channel; uint32_t timestamp; } meta_t;
typedef struct { uint8_t *src_addr, *des_addr; meta_t *rx_ctrl; } esp_now_recv_info_t;
static bool rx_ready, reserved, cancel, notify;
static unsigned frequency_mhz;
static int64_t now;
static char error[128];
static int64_t esp_timer_get_time(void) {return ++now;}
static bool lab_mode_reserved(void) {return reserved;}
static bool lab_mode_command(const char *s, bool idle, char *out, size_t n) {
    snprintf(out,n,"@MODE 1 020000000001 0123456789abcdef iq elf elf valid 1 -\n");
    return idle && !strcmp(s,"MINFO");
}
#define ESP_OK 0
#define WIFI_SECOND_CHAN_NONE 0
#define esp_wifi_get_channel(c,s) (assert(*(s)==255),*(c)=11,*(uint8_t*)(s)=0,0)
#define esp_now_register_recv_cb(fn) 0
#define esp_now_unregister_recv_cb() 0
#define esp_now_init() 0
#define esp_now_deinit() 0
#define esp_wifi_set_mode(m) 0
#define esp_wifi_set_channel(m,s) 0
#define esp_wifi_set_promiscuous(p) 0
#define uart_wait_tx_done(u,t) 0
#define uart_get_buffered_data_len(u,p) (*(p)=cancel,0)
#define send_bytes(s,n) true
#define reply(s) strcpy(error,(s))
#define xTaskGetCurrentTaskHandle() 1
#define xTaskNotifyGive(t) (notify=true)
static bool take(void){now+=2000; return false;}
#define ulTaskNotifyTake(c,t) take()
#define vTaskDelay(t) (now+=1000)
#include "iq_rx_bench.h"
#define ARM "IARM 0123456789abcdef 020000000002 1 "
#define TAG "0101010101010101010101010101010101010101010101010101010101010101"
#define LINE ARM TAG " 50000 5000"
int main(void) {
    char line[256];
    reserved=true; assert(!bench_parse(strcpy(line,LINE))); reserved=false;
    assert(!bench_parse(strcpy(line, LINE " extra")));
    assert(!bench_parse(strcpy(line, ARM TAG " 4999 5000")));
    assert(!bench_parse(strcpy(line, ARM TAG " 5000 30001")));
    assert(!bench_parse(strcpy(line, ARM TAG " 5000 999")));
    assert(!bench_parse(strcpy(line, ARM TAG " 500001 30000")));
    strcpy(line,LINE); line[5]='1'; assert(!bench_parse(line));
    strcpy(line,LINE); line[33]='1'; assert(!bench_parse(line));
    assert(bench_parse(strcpy(line,LINE)));
    assert(!bench_take() && !strcmp(error,"ERR IARM TIMEOUT\n") && !bench.armed);
    assert(!memcmp(bench.tag,(uint8_t[32]){0},32));
    assert(bench_parse(strcpy(line,LINE)));
    cancel=true; assert(!bench_take() && !strcmp(error,"ERR IARM CANCELLED\n"));
    cancel=false; assert(bench_parse(strcpy(line,LINE)));
    uint8_t dst[6]={255,255,255,255,255,255};
    meta_t rx={11,UINT32_MAX}; esp_now_recv_info_t info={bench.source,dst,&rx};
    iq_tx_frame_t f={.magic={'I','Q','B','1'},.kind='R',.channel=11,.round_id=1};
    memcpy(f.source,bench.source,6); memset(f.token,1,32);
    bench.armed=1; bench.expires=now+100000;
    #define RECEIVE() bench_recv(&info,(uint8_t*)&f,sizeof(f))
    rx.channel=1; RECEIVE(); assert(!notify); rx.channel=11;
    dst[0]=0; RECEIVE(); assert(!notify); dst[0]=255;
    f.round_id++; RECEIVE(); assert(!notify); f.round_id--;
    f.token[31]++; RECEIVE(); assert(!notify); f.token[31]--;
    f.kind='A'; RECEIVE(); assert(!notify); f.kind='R';
    RECEIVE(); assert(notify && !bench.armed && bench.rx_us==UINT32_MAX);
    notify=false; RECEIVE(); assert(!notify);
    assert(bench_wait() && bench_gate());
    now+=200; assert(!bench_gate()); bench_result();
    assert(!strncmp(error,"@ANCHOR 1 4294967295 ",21));
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / "mock.exe"
    subprocess.run(
        [cc, "-std=c11", "-I", tmp_path, "-I", dual.MODE, source, "-o", binary],
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)
