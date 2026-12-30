"""Local, single-board CSI/IQ installation after isolated pair verification.

Dry run is the default. Do not use an individual app's idf.py flash target.
No whole-chip erase or flash dump. Only a known, idle CSI board is eligible.
"""

import argparse
import json
import struct
import time
import zlib
from contextlib import closing
from pathlib import Path

from csi_lab.board_info import SERIALS, open_port, verify_usb
from csi_lab.hardware.iq_mode import ModeInfo

from . import iq_blocks_overlay as blocks
from . import iq_build_s31_core as core
from . import iq_dual_build as dual
from .iq_build import TARGETS, digest
from .iq_inventory import info, partitions

OLD = {
    "c5": "b9118aa3840f7c042a4dea8dae339d07a6e69f3716102174cc87b18046276295",
    "s31": "a8cd6f853c0d9afaf567ce2b28920b2e5635e816e17e1721080f9b125020bd5f",
}
MODEL = (0x200000, 0xE00000)
CONTROL = (0x412000, 0x6000)
SIZE = {"c5": "32MB", "s31": "16MB"}
# Existing rollback-enabled S31 loaders in the lab. The UART-only test
# keeps the installed loader, as does the subsequent field restore.
S31_LOADERS = frozenset(
    (
        "59ee1b71f2bc7ac37bdaaef330650061bdb87cda8ba1fda9cecb3e93fd821e98",
        "45637e750395e8ba2264bc456201d41a71ceb6228a1d54b888cd5accf115ea35",
        "e205a2da822e87bb7e899e450fd6c208225d19603e99e8a95cfdbbbdcbc59482",
        "ef9d847e6a5f824e709f4f073e4c6e1b124be6660b1fa0077f21c4ccb6557265",
    )
)


def initial_ota():
    # IDF esp_ota_select_entry_t with VALID (2), ota_seq 1 -> ota_0.
    seq = struct.pack("<I", 1)
    record = seq + b"\xff" * 20 + struct.pack("<II", 2, zlib.crc32(seq, 0xFFFFFFFF))
    return record.ljust(8192, b"\xff")


def load_pair(csi_dir, iq_dir):
    if blocks.is_short_build(iq_dir):
        csi = dual.report(csi_dir, for_short_blocks=True)
        iq = dual.report(iq_dir, for_short_blocks=True)
    else:
        csi = dual.report(csi_dir)
        iq = (
            dual.report(iq_dir, for_s31_core=True)
            if csi.get("s31_core_reset")
            else dual.report(iq_dir)
        )
    pair = dual.check_pair(csi, iq)
    target = pair["target"]
    if any(
        digest((dual.MODE / f).read_bytes()) != sha
        for app in (csi, iq)
        for key in ("mode_sources", "bench_sources", "maintenance_sources")
        for f, sha in app.get(key, {}).items()
    ):
        raise ValueError("双应用控制代码已修改，请重新构建")
    for group, folder in (
        ("stream_sources", "iq_stream"),
        ("blocks_sources", "iq_blocks"),
    ):
        for name, sha in iq.get(group, {}).items():
            if iq.get("short_blocks") and name == blocks.MODULE.name:
                data = blocks.short_module()
            elif name == "s31_phy.inc":
                from .iq_stream_overlay import _phy

                data = _phy()
            else:
                data = (dual.MODE.parent / folder / name).read_bytes()
            if digest(data) != sha:
                raise ValueError("S31 候选源码已修改，请重新构建")
    csi_b, iq_b = csi_dir / "b", iq_dir / "b"
    table = (csi_b / "partition_table/partition-table.bin").read_bytes()
    if (
        digest(table) != dual.TABLE_SHA256
        or len(partitions(table.ljust(4096, b"\xff"))) != 6
    ):
        raise ValueError("候选分区布局不符")
    images = {
        "csi": (csi_b / "csi_dual.bin").read_bytes(),
        "iq": (iq_b / (TARGETS[target][1] + ".bin")).read_bytes(),
        "bootloader": (csi_b / "bootloader/bootloader.bin").read_bytes(),
    }
    for key, data in images.items():
        if digest(data) != pair[key]["sha256"]:
            raise ValueError("构建目录发生变化")
    return pair, [
        (0x210000, images["iq"]),
        (0x410000, initial_ota()),
        (0x10000, images["csi"]),
        (0x2000, images["bootloader"]),
        (0x8000, table),
    ]


def erase_plan(target, table, allow_model):
    old = digest(table)
    if old == dual.TABLE_SHA256:
        # IDF emits a 0xC00-byte table, with the last 0x400 bytes erased on flash.
        return [CONTROL]
    if (
        len(table) == 4096
        and digest(table[:0xC00]) == dual.TABLE_SHA256
        and table[0xC00:] == b"\xff" * 1024
    ):
        return [CONTROL]
    if old != OLD[target]:
        raise ValueError("原分区表未知，拒绝写入")
    if target != "s31":
        if allow_model:
            raise ValueError("仅 S31 可以清理 model")
        return [CONTROL]
    if not allow_model or not any(
        p["label"] == "model" and (int(p["offset"], 16), int(p["size"], 16)) == MODEL
        for p in partitions(table)
    ):
        raise ValueError("清理 S31 的旧 model 分区需要明确指定 --clear-model")
    return [MODEL]


def verify_identity(target, expected, rom, size):
    if (
        rom.CHIP_NAME.lower().replace("-", "") != "esp32" + target
        or bytes(rom.read_mac()).hex() != expected
        or size != SIZE[target]
        or rom.get_secure_boot_enabled()
        or rom.get_flash_encryption_enabled()
    ):
        raise ValueError("ROM 身份、容量或安全状态不符，拒绝写入")


def program(
    tool,
    esp,
    target,
    chunks,
    clear_model,
    *,
    iq_only=False,
    s31_reset_source=None,
    s31_core_reset=False,
    short_blocks=False,
):
    def read(at, n):
        buf = tool.read_flash(esp, at, n, no_progress=True)
        if len(buf) != n:
            raise ValueError("读取不完整")
        return buf

    table = read(0x8000, 4096)
    erases = erase_plan(target, table, clear_model)
    if digest(table) == OLD["c5"] and read(*CONTROL) != b"\xff" * CONTROL[1]:
        raise ValueError("C5 预留控制区已有内容，需单独检查")
    if [at for at, _ in chunks] != [0x210000, 0x410000, 0x10000, 0x2000, 0x8000]:
        raise ValueError("写入列表意外改变")
    for (at, chunk), limit in zip(
        chunks, (0x200000, 8192, 0x200000, 0x6000, 4096), strict=True
    ):
        if not 0 < len(chunk) <= limit:
            raise ValueError("写入超出分区")
    if short_blocks:
        if (
            target != "s31"
            or clear_model
            or iq_only
            or s31_core_reset
            or s31_reset_source is not None
        ):
            raise ValueError("仅 S31 原普通 IQ 槽可改装双长度 IQB1")
        (_, iq), _, (_, csi), _, (_, layout) = chunks
        dual.check_image(csi, "s31", "csi", s31_core_reset=True)
        dual.check_image(iq, "s31", "iq", blocks_bench=True, short_blocks=True)
        if (
            digest(layout) != dual.TABLE_SHA256
            or table != layout.ljust(4096, b"\xff")
            or digest(read(0x2000, 14560)) not in S31_LOADERS
            or read(0x10000, len(csi)) != csi
            or digest(read(0x210000, core.IQ_BYTES)) != core.IQ_SHA256
        ):
            raise ValueError("双长度 IQB1 要求已验 S31 静默 CSI、原普通 IQ 和已知双槽")

        def protected_slots():
            return digest(read(0x2000, 0xE000) + read(0x410000, 0x8000))

        before = protected_slots()
        tool.write_flash(esp, [(0x210000, iq)], no_progress=True)
        if (
            read(0x210000, len(iq)) != iq
            or protected_slots() != before
            or read(0x10000, len(csi)) != csi
        ):
            raise RuntimeError("S31 双长度 IQB1 或保护区回读不一致")
        return
    if blocks.SHORT_MARKER.encode() in chunks[0][1]:
        raise ValueError("双长度 IQB1 不能通过常规入口安装")
    if s31_reset_source is None and (
        s31_core_reset
        or any(
            token.encode() in chunks[i][1]
            for i in (0, 2)
            for token in (dual.iq_build_s31_reset.MARKER, core.MARKER)
        )
    ):
        raise ValueError("复位镜像不能通过常规入口安装")
    if s31_reset_source is not None:
        # Start only from an idle 0.5.0 field restore, with validated OTA_0
        # already selected. Do not erase or replace any non-app partition.
        (_, iq), (_, ota), (_, csi), _, (_, layout) = chunks
        if target != "s31" or clear_model or iq_only:
            raise ValueError("仅允许 S31 完整复位试验")
        dual.check_image(iq, "s31", "iq", s31_reset_bench=not s31_core_reset)
        dual.check_image(
            csi,
            "s31",
            "csi",
            s31_reset_bench=not s31_core_reset,
            s31_core_reset=s31_core_reset,
        )
        active = read(0x10000, 208)
        if (
            digest(layout) != dual.TABLE_SHA256
            or table != layout.ljust(4096, b"\xff")
            or digest(read(0x2000, 14560)) not in S31_LOADERS
            or ota != initial_ota()
            or read(0x410000, len(ota)) != ota
            or active[0] != 0xE9
            or active[176:184].hex() != s31_reset_source
        ):
            raise ValueError(
                "复位试验要求匹配的现场应用、已知双槽表、启动器及有效 CSI 首槽"
            )

        def fingerprint():
            return digest(read(0x2000, 0xE000) + read(0x410000, 0x8000))

        updates = ((0x210000, iq), (0x10000, csi))
        if s31_core_reset:
            if digest(iq) != core.IQ_SHA256 or read(0x210000, len(iq)) != iq:
                raise ValueError("S31 系统复位要求原有的完整普通 IQ 槽")
            updates = ((0x10000, csi),)
        protected = fingerprint()
        for at, data in updates:
            tool.write_flash(esp, [(at, data)], no_progress=True)
            if (
                read(at, len(data)) != data
                or fingerprint() != protected
                or s31_core_reset
                and read(0x210000, len(iq)) != iq
            ):
                raise RuntimeError("S31 双槽回读或保护区核验失败")
        return
    if iq_only:
        # The UART preflight proved an idle, confirmed OTA_0. Replace only
        # the inactive payload. Never reset boot selection or the journal.
        (_, iq), _, (_, csi), (_, loader), (_, layout) = chunks
        if (
            clear_model
            or digest(layout) != dual.TABLE_SHA256
            or table != layout.ljust(4096, b"\xff")
            or read(0x2000, len(loader)) != loader
            or len(csi) < 208
            or read(0x10000, 208) != csi[:208]
        ):
            raise ValueError("仅更新 IQ 要求现有双槽、启动器和 CSI 版本一致")
        protected = digest(read(0x410000, 0x8000) + read(0x9000, 0x7000))
        tool.write_flash(esp, [(0x210000, iq)], no_progress=True)
        if read(0x210000, len(iq)) != iq:
            raise RuntimeError("IQ 槽回读不一致")
        if digest(read(0x410000, 0x8000) + read(0x9000, 0x7000)) != protected:
            raise RuntimeError("保护区发生变化")
        return
    protected = digest(read(0x9000, 0x7000))
    for start, length in erases:
        tool.erase_region(esp, start, length)
    if read(*CONTROL) != b"\xff" * CONTROL[1]:
        raise RuntimeError("control 擦除未完成")
    for at, data in chunks:
        tool.write_flash(esp, [(at, data)], no_progress=True)
        if read(at, len(data)) != data:
            raise RuntimeError(f"镜像回读不一致 {at:#x}，停止")
    if digest(read(0x9000, 0x7000)) != protected:
        raise RuntimeError("原 NVS 或 PHY 发生变化")


def check_running(board, pair, mac, boot):
    for _ in range(15):
        time.sleep(0.65)
        try:
            after = info(board)
        except (OSError, ValueError, RuntimeError):
            continue
        if (
            after["physical_id"] != mac
            or after["boot_id"] == boot
            or after["firmware"] != "0.6.0"
            or after["protocols"] != [3]
            or after["build_id"] != pair["csi"]["elf_sha256"][:16]
        ):
            raise RuntimeError("CSI 未恢复到新构建")
        if pair.get("s31_reset_bench") and (
            after.get("built_at") != "S31_RESET_ONLY"
            or after.get("paths") != ["usb"]
            or after.get("slots") != 0
            or after.get("psram_bytes") != 0
            or after.get("bands") != []
            or after.get("modes") != []
        ):
            raise RuntimeError("S31 复位候选不应报告任何射频或采样能力")
        if pair.get("s31_core_reset") and (
            not after.get("modes")
            or not after.get("bands")
            or not {"usb", "ethernet", "air"}.issubset(after.get("paths", ()))
        ):
            raise RuntimeError("S31 常规 CSI 缺少原有采集能力")
        verify_usb(board)
        baud = 921600 if pair["target"] == "s31" else 4000000
        with closing(open_port(board["port"], baud)) as port:
            port.timeout = 1.0
            port.write(b"MINFO\n")
            result = ModeInfo.parse(port.readline(257))
        if (
            result.mac != mac
            or not result.idle
            or result.running != "csi"
            or result.state != "valid"
            or result.running_elf != pair["csi"]["elf_sha256"]
            or result.other_elf != pair["iq"]["elf_sha256"]
            or (pair.get("s31_reset_bench") and result.boot != after["boot_id"])
        ):
            raise RuntimeError("双槽自检未通过")
        return after["build_id"]
    raise RuntimeError("CSI 启动后无应答，需要进行串口恢复")


def check_radio_role(board, pair):
    # These two lab binaries are bound to different physical boards.
    role = pair.get("radio_app")
    if role is not None and (
        pair["target"] != "c5" or {"csi": 0, "iq": 1}.get(role) != board["firmware_id"]
    ):
        raise ValueError("专用桥仅限 C5 A，无线回读接收端仅限 C5 B")


def check_reset_scope(
    board,
    pair,
    *,
    s31_reset_bench,
    iq_only,
    clear_model,
    s31_core_reset=False,
    short_blocks=False,
):
    from .iq_build_s31_reset import MARKER, markers

    if (
        short_blocks
        or "short_blocks" in pair
        or blocks.SHORT_MARKER in pair.get("iq", {}).get("commands", ())
    ):
        if (
            not short_blocks
            or s31_core_reset
            or s31_reset_bench
            or iq_only
            or clear_model
            or board["firmware_id"] != 2
            or pair.get("target") != "s31"
            or not core.distinct_iq_digest(pair.get("iq", {}).get("sha256"))
            or set(pair)
            - {
                "target",
                "partition_sha256",
                "bootloader",
                "hardware_tested",
                "s31_core_reset",
                "blocks_bench",
                "short_blocks",
                "csi",
                "iq",
            }
            or not all(
                pair.get(key) is True
                for key in ("blocks_bench", "short_blocks", "s31_core_reset")
            )
            or tuple(pair.get("csi", {}).get("commands", ()))
            != dual.COMMANDS + ("@LAB ", core.MARKER)
            or tuple(pair.get("iq", {}).get("commands", ()))
            != dual.COMMANDS
            + dual.IQ_MARKERS["s31"]
            + blocks.MARKERS
            + (blocks.SHORT_MARKER,)
        ):
            raise ValueError("S31 双长度 IQB1 需要静默 CSI 及显式 --short-blocks")
        return

    if (
        s31_core_reset
        or "s31_core_reset" in pair
        or any(
            core.MARKER in pair.get(a, {}).get("commands", ()) for a in ("csi", "iq")
        )
    ):
        if (
            not s31_core_reset
            or s31_reset_bench
            or iq_only
            or clear_model
            or "s31_reset_bench" in pair
            or pair.get("s31_core_reset") is not True
            or board["firmware_id"] != 2
            or pair.get("target") != "s31"
            or tuple(pair.get("csi", {}).get("commands", ()))
            != dual.COMMANDS + ("@LAB ", core.MARKER)
            or tuple(pair.get("iq", {}).get("commands", ()))
            != dual.COMMANDS + dual.IQ_MARKERS["s31"]
            or pair.get("iq", {}).get("sha256") != core.IQ_SHA256
        ):
            raise ValueError("仅 S31 静默 CSI 与原普通 IQ 可指定 --s31-core-reset")
        return

    tagged = any(
        s.startswith((MARKER, "@SRESET "))
        for app in ("csi", "iq")
        for s in pair.get(app, {}).get("commands", ())
    )
    if not s31_reset_bench and "s31_reset_bench" not in pair and not tagged:
        return
    if (
        not s31_reset_bench
        or iq_only
        or clear_model
        or pair.get("s31_reset_bench") is not True
        or pair.get("target") != "s31"
        or board["firmware_id"] != 2
        or any(
            tuple(pair.get(app, {}).get("commands", ())) != dual.COMMANDS + markers(app)
            for app in ("csi", "iq")
        )
    ):
        raise ValueError(
            "复位试验仅接受完整配对的 S31 串口双槽和显式 --s31-reset-bench"
        )


def install(
    board,
    mac,
    pair,
    chunks,
    clear_model,
    *,
    iq_only=False,
    s31_reset_bench=False,
    s31_core_reset=False,
    short_blocks=False,
):
    check_reset_scope(
        board,
        pair,
        s31_reset_bench=s31_reset_bench,
        s31_core_reset=s31_core_reset,
        short_blocks=short_blocks,
        iq_only=iq_only,
        clear_model=clear_model,
    )
    import esptool

    target = pair["target"]
    check_radio_role(board, pair)
    before = info(board)
    if (
        before["physical_id"] != mac
        or before["protocols"] != [3]
        or before["firmware"] not in ("0.5.0", "0.6.0")
        or (board["firmware_id"] == 2) != (target == "s31")
        or (s31_reset_bench or s31_core_reset)
        and before["firmware"] != "0.5.0"
    ):
        raise ValueError("板卡和应用不匹配")
    verify_usb(board)
    if iq_only or short_blocks:
        baud = 921600 if target == "s31" else 4000000
        with closing(open_port(board["port"], baud)) as port:
            port.timeout = 1.0
            port.write(b"MINFO\n")
            current = ModeInfo.parse(port.readline(257))
        if (
            clear_model
            or before["firmware"] != "0.6.0"
            or current.mac != mac
            or current.running != "csi"
            or current.state != "valid"
            or not current.idle
            or current.running_elf != pair["csi"]["elf_sha256"]
            or not current.other_elf
            or short_blocks
            and (
                before["build_id"] != current.running_elf[:16]
                or current.other_elf != core.IQ_ELF
            )
        ):
            raise ValueError("仅更新 IQ 要求空闲并已确认的配套 CSI 应用")
    with esptool.detect_chip(board["port"], connect_attempts=3) as rom:
        esp = rom
        try:
            esptool.attach_flash(rom)
            verify_identity(target, mac, rom, esptool.detect_flash_size(rom))
            esp = esptool.run_stub(rom)
            esptool.attach_flash(esp)
            esp.change_baud(921600)
            program(
                esptool,
                esp,
                target,
                chunks,
                clear_model,
                iq_only=iq_only,
                s31_reset_source=before["build_id"]
                if s31_reset_bench or s31_core_reset
                else None,
                s31_core_reset=s31_core_reset,
                short_blocks=short_blocks,
            )
        finally:
            esptool.reset_chip(esp)
    return check_running(board, pair, mac, before["boot_id"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("csi", type=Path)
    p.add_argument("iq", type=Path)
    p.add_argument("--port", required=True)
    p.add_argument("--serial", required=True, choices=tuple(SERIALS))
    p.add_argument("--mac", required=True)
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--clear-model", action="store_true")
    scope.add_argument("--iq-only", action="store_true", help="只更新非活动 IQ 槽")
    scope.add_argument(
        "--short-blocks",
        action="store_true",
        help="仅将静默 S31 的原普通 IQ 槽更新为双长度 IQB1",
    )
    scope.add_argument(
        "--s31-reset-bench", action="store_true", help="仅安装 S31 串口复位试验双槽"
    )
    scope.add_argument(
        "--s31-core-reset",
        action="store_true",
        help="仅安装静默 S31 CSI，保留并核验普通 IQ 槽",
    )
    p.add_argument("--install", action="store_true")
    args = p.parse_args()
    board = {
        "hardware_id": args.serial,
        "port": args.port,
        "firmware_id": SERIALS[args.serial],
    }
    pair, chunks = load_pair(args.csi, args.iq)
    check_reset_scope(
        board,
        pair,
        s31_reset_bench=args.s31_reset_bench,
        s31_core_reset=args.s31_core_reset,
        short_blocks=args.short_blocks,
        iq_only=args.iq_only,
        clear_model=args.clear_model,
    )
    check_radio_role(board, pair)
    if (pair["target"] == "s31") != (board["firmware_id"] == 2):
        p.error("目标板型与 USB 不符")
    if args.clear_model and pair["target"] != "s31":
        p.error("C5 没有 model 分区")
    binding = {
        "serial": args.serial,
        "mac": args.mac,
        "model": pair["target"].upper(),
        "csi_elf": pair["csi"]["elf_sha256"],
        "iq_elf": pair["iq"]["elf_sha256"],
        **(
            {
                "iq_reset": "software"
                if args.s31_reset_bench or args.s31_core_reset or args.short_blocks
                else "uart_rts"
            }
            if pair["target"] == "s31"
            else {}
        ),
    }
    print(json.dumps(binding), flush=True)
    if args.install:
        print(
            "Verified boot",
            install(
                board,
                args.mac,
                pair,
                chunks,
                args.clear_model,
                iq_only=args.iq_only,
                s31_reset_bench=args.s31_reset_bench,
                s31_core_reset=args.s31_core_reset,
                short_blocks=args.short_blocks,
            ),
        )
    else:
        print("Dry run only, no hardware access.")


if __name__ == "__main__":
    main()
