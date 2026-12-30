"""Read one idle, previously enrolled CSI board. Requires a maintenance reset.

Run with the ESP-IDF Python environment. No flash writes, firmware upload,
key dumps or radio discovery. Reads only the installed partition table.
"""

import argparse
import hashlib
import json
import struct
import time
from contextlib import closing

from csi_lab.board_info import Lab, open_port, query, verify_usb


def partitions(raw):
    if len(raw) != 4096:
        raise ValueError("未读取完整分区表")
    entries = []
    for pos in range(0, 0xC00, 32):
        block = raw[pos : pos + 32]
        if block[:2] == b"\xeb\xeb":
            # IDF partition-table format includes this checksum before erased bytes.
            if block[16:] != hashlib.md5(raw[:pos], usedforsecurity=False).digest():
                raise ValueError("分区表校验失败")
            if not entries:
                raise ValueError("空分区表")
            return entries
        magic, kind, sub, offset, size, label, flags = struct.unpack(
            "<HBBII16sI", block
        )
        if magic != 0x50AA or not size or offset < 0x9000 or offset % 4096:
            raise ValueError("分区表项非法或加密")
        entries.append(
            {
                "label": label.split(b"\0")[0].decode("ascii"),
                "type": kind,
                "subtype": sub,
                "offset": hex(offset),
                "size": hex(size),
                "flags": flags,
            }
        )
    raise ValueError("未发现分区表校验记录")


def info(board):
    verify_usb(board)
    fid = board["firmware_id"]
    with closing(Lab()) as lab:
        lab.ports[fid] = open_port(board["port"], 921600 if fid == 2 else 4000000)
        result = query(lab, fid, fid)
        if not result or not result["idle"]:
            raise RuntimeError("板卡未应答或正在工作")
        return result


def inspect(board, expected):
    import esptool

    before = info(board)
    if before["physical_id"] != expected:
        raise ValueError("设备身份发生变化")
    verify_usb(board)
    with esptool.detect_chip(board["port"], connect_attempts=3) as rom:
        try:
            if bytes(rom.read_mac()).hex() != expected:
                raise ValueError("ROM 与 CSI 身份不一致")
            chip = rom.get_chip_description()
            esptool.attach_flash(rom)
            esptool.flash_id(rom)
            secure = bool(rom.get_secure_boot_enabled())
            encrypted = bool(rom.get_flash_encryption_enabled())
            print(chip, "secure_boot", secure, "flash_encrypted", encrypted, flush=True)
            if secure or encrypted:
                raise ValueError("已启用安全启动或 Flash 加密，仅记录状态")
            raw = esptool.read_flash(rom, 0x8000, 4096, no_progress=True)
            entries = partitions(raw)
        finally:
            esptool.reset_chip(rom)
    for _ in range(12):
        time.sleep(0.6)
        try:
            after = info(board)
        except (OSError, ValueError, RuntimeError):
            continue
        if after["boot_id"] != before["boot_id"] and all(
            before[k] == after[k] for k in ("physical_id", "build_id", "firmware")
        ):
            return {
                "chip": chip,
                "partition_sha256": hashlib.sha256(raw).hexdigest(),
                "partitions": entries,
                "boot_changed": True,
                "application": after["build_id"],
            }
    raise RuntimeError("重启后未能确认原 CSI 应用，停止核验")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mac", required=True)
    parser.add_argument("--fid", type=int, choices=range(3), required=True)
    parser.add_argument("--allow-reset", action="store_true", required=True)
    args = parser.parse_args()
    result = inspect(
        {"port": args.port, "hardware_id": args.serial, "firmware_id": args.fid},
        args.mac,
    )
    print(json.dumps(result))
