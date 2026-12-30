"""Restore one idle, dual-slot CSI 0.6.0 board for the 0.5.0 field Hub.

Default is entirely offline. With --install, stop any Agent using the UART
first. Retains the dual bootloader, partition table, NVS, PHY and control
partition. The restored CSI application has no mode-switch commands.
"""

import argparse
import json
import re
import time
from contextlib import closing
from pathlib import Path

from . import iq_install as installer

# Only the archived ordinary dual builds and the original field binaries.
# Pin the inputs themselves, independent of mutable build reports or sources.
PINS = {
    "c5": {
        "csi": "76cf02eb84c22c2b6e57477054f57351ec89f7d478e339b29eb56a052497a6d1",
        "iq": "f046a051ce0a7407ea8c4cabecb119da656c6197513463e3e630ef7780bc3e22",
        "field": "ea2bf69f542ea62ba23816adbbfc37b94ce67e2fe12162793667ae2b23d0b7a4",
    },
    "s31": {
        "csi": "3358b832e71a3483fc871fb2b50b9a5938dc6df6d3fe933ae493204ee9a43b4e",
        "iq": "78a6255dfe4603fe97876493cfac1aaba0ccbcfdf65a1ef3321fdc1ffb2b4800",
        "field": "02853c9172febd98b36fcd5f535a11968558aa22b633898e20a417d4d5a7508e",
    },
}


def validate(target, role, data):
    if (
        not 208 <= len(data) <= installer.dual.SLOT_SIZE
        or installer.digest(data) != PINS[target][role]
    ):
        raise ValueError(f"{target} {role} 镜像未列入现场回退清单")


def load(target, csi_dir, iq_dir, field):
    if field.name != "csi_dual.bin":
        raise ValueError("需指定原版 csi_dual.bin")
    images = {}
    for role, path in (
        ("csi", csi_dir / "b/csi_dual.bin"),
        ("iq", iq_dir / "b" / (installer.TARGETS[target][1] + ".bin")),
        ("field", field),
    ):
        # IDF emits the first app address even for the standalone IQ build.
        # Never use those flash recipes to program a dual-slot board.
        args = json.loads((path.parent / "flasher_args.json").read_text("utf-8"))
        if (
            args["app"]["offset"] != "0x10000"
            or args["app"]["file"] != path.name
            or args["app"]["encrypted"] != "false"
            or args["flash_files"].get("0x10000") != path.name
            or args["extra_esptool_args"]["chip"] != "esp32" + target
        ):
            raise ValueError(f"{role} 应用目标或 0x10000 偏移不符")
        if role != "field":
            table = (path.parent / "partition_table/partition-table.bin").read_bytes()
            if installer.digest(table) != installer.dual.TABLE_SHA256:
                raise ValueError("候选双槽分区表不符")
        images[role] = path.read_bytes()
        validate(target, role, images[role])
    return images["field"], images["iq"]


def check_idle(board, target, mac):
    if (board["firmware_id"] == 2) != (target == "s31"):
        raise ValueError("板型不匹配")
    installer.verify_usb(board)
    baud = 921600 if target == "s31" else 4000000
    with closing(installer.open_port(board["port"], baud)) as port:
        port.timeout = 1
        request = b"\nMINFO\n" if target == "s31" else b"MINFO\n"
        if port.write(request) != len(request):
            raise OSError("MINFO 写入不完整")
        for _ in range(4):
            reply = port.readline(257)
            if not reply or reply.startswith(b"@MODE "):
                break
        mode = installer.ModeInfo.parse(reply)
    if (
        mode.mac != mac
        or mode.running != "csi"
        or mode.state != "valid"
        or not mode.idle
        or not mode.other_elf
    ):
        raise ValueError("双槽自检失败，拒绝回退")
    before = installer.info(board)
    if (
        before["physical_id"] != mac
        or before["firmware"] != "0.6.0"
        or before["protocols"] != [3]
        or not before["idle"]
        or mode.running_elf[:16] != before["build_id"]
    ):
        raise ValueError("仅限已登记且空闲的 CSI 0.6.0 板卡")
    return before, mode


def program(tool, esp, target, field, iq, mode):
    def read(at, n):
        data = tool.read_flash(esp, at, n, no_progress=True)
        if len(data) != n:
            raise ValueError("读取不完整")
        return data

    def protected():
        return installer.digest(read(0x2000, 0xE000)), installer.digest(
            read(*installer.CONTROL)
        )

    validate(target, "field", field)
    validate(target, "iq", iq)
    table = read(0x8000, 4096)
    if (
        installer.digest(table[:0xC00]) != installer.dual.TABLE_SHA256
        or table[0xC00:] != b"\xff" * 1024
    ):
        raise ValueError("当前分区表不是已知双槽布局")
    for at, expected in ((0x10000, mode.running_elf), (0x210000, mode.other_elf)):
        header = read(at, 208)
        if header[0] != 0xE9 or header[176:208].hex() != expected:
            raise ValueError("当前槽镜像与 MINFO 不一致")
    saved = protected()
    for at, data in (
        (0x210000, iq),
        (0x10000, field),
        (0x410000, installer.initial_ota()),
    ):
        tool.write_flash(esp, [(at, data)], no_progress=True)
        if read(at, len(data)) != data:
            raise RuntimeError(f"镜像回读不一致 {at:#x}，停止")
    if protected() != saved:
        raise RuntimeError("启动器、分区表、NVS、PHY 或控制区发生变化")


def install(board, target, mac, field, iq):
    import esptool

    before, mode = check_idle(board, target, mac)
    installer.verify_usb(board)
    with esptool.detect_chip(board["port"], connect_attempts=3) as rom:
        esp = rom
        try:
            esptool.attach_flash(rom)
            installer.verify_identity(target, mac, rom, esptool.detect_flash_size(rom))
            esp = esptool.run_stub(rom)
            esptool.attach_flash(esp)
            esp.change_baud(921600)
            program(esptool, esp, target, field, iq, mode)
        finally:
            esptool.reset_chip(esp)
    for _ in range(15):
        time.sleep(0.65)
        try:
            after = installer.info(board)
        except (OSError, ValueError, RuntimeError):
            continue
        if (
            after["physical_id"] != mac
            or after["boot_id"] == before["boot_id"]
            or not after["idle"]
            or after["firmware"] != "0.5.0"
            or after["protocols"] != [3]
            or after["build_id"] != field[176:184].hex()
        ):
            raise RuntimeError("现场 CSI 重启验证未通过")
        return {
            "success": True,
            "mac": mac,
            "previous_boot_id": before["boot_id"],
            "boot_id": after["boot_id"],
            "build_id": after["build_id"],
            "firmware": after["firmware"],
        }
    raise RuntimeError("回退后 CSI 无应答，需串口检查")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("csi", type=Path)
    parser.add_argument("iq", type=Path)
    parser.add_argument("field", type=Path)
    parser.add_argument("--port", required=True)
    parser.add_argument("--serial", required=True, choices=tuple(installer.SERIALS))
    parser.add_argument("--mac", required=True)
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{12}", args.mac):
        parser.error("MAC 需为 12 位小写十六进制")
    board = {
        "hardware_id": args.serial,
        "port": args.port,
        "firmware_id": installer.SERIALS[args.serial],
    }
    target = "s31" if board["firmware_id"] == 2 else "c5"
    field, iq = load(target, args.csi, args.iq, args.field)
    print(
        json.dumps(
            {
                "dry_run": not args.install,
                "serial": args.serial,
                "mac": args.mac,
                "target": target,
                "expected_build_id": field[176:184].hex(),
                "images": PINS[target],
            }
        ),
        flush=True,
    )
    if args.install:
        print(json.dumps(install(board, target, args.mac, field, iq)), flush=True)


if __name__ == "__main__":
    main()
