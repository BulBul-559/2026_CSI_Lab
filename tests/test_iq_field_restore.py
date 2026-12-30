"""Offline field restoration tests. All UART and flash access is simulated."""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from tools.acceptance import iq_field_restore as restore

inst = restore.installer
MAC = "020000000001"
TABLE = b"\x15" * 0xC00


def image(byte):
    return b"\xe9" + bytes([byte]) * 255


@pytest.fixture
def bench(tmp_path, monkeypatch):
    def prepare(target):
        serial = next(
            key for key, fid in inst.SERIALS.items() if (fid == 2) == (target == "s31")
        )
        field = tmp_path / "field/csi_dual.bin"
        files = {
            "csi": tmp_path / "csi/b/csi_dual.bin",
            "iq": tmp_path / "iq/b" / (inst.TARGETS[target][1] + ".bin"),
            "field": field,
        }
        pins = {}
        for i, (role, path) in enumerate(files.items(), 1):
            path.parent.mkdir(parents=True)
            path.write_bytes(image(i))
            pins[role] = inst.digest(path.read_bytes())
            (path.parent / "flasher_args.json").write_text(
                json.dumps(
                    {
                        "app": {
                            "offset": "0x10000",
                            "file": path.name,
                            "encrypted": "false",
                        },
                        "flash_files": {"0x10000": path.name},
                        "extra_esptool_args": {"chip": "esp32" + target},
                    }
                )
            )
            if role != "field":
                (path.parent / "partition_table").mkdir()
                (path.parent / "partition_table/partition-table.bin").write_bytes(TABLE)
        monkeypatch.setitem(restore.PINS, target, pins)
        monkeypatch.setattr(inst.dual, "TABLE_SHA256", inst.digest(TABLE))
        args = [
            "restore",
            str(tmp_path / "csi"),
            str(tmp_path / "iq"),
            str(field),
            "--port",
            "FAKE",
            "--mac",
            MAC,
            "--serial",
            serial,
        ]
        monkeypatch.setattr(sys, "argv", args)

        data = bytearray(b"\xff" * 0x420000)
        data[0x8000:0x8C00] = TABLE
        data[0x2000:0x8000] = b"b" * 0x6000
        data[0x9000:0x10000] = b"n" * 0x7000
        data[0x412000:0x418000] = b"c" * 0x6000
        data[0x10000:0x10100] = image(4)
        data[0x210000:0x210100] = image(5)
        before = {
            "physical_id": MAC,
            "idle": True,
            "firmware": "0.6.0",
            "protocols": [3],
            "boot_id": "10" * 8,
            "build_id": "04" * 8,
        }
        after = dict(before, firmware="0.5.0", boot_id="11" * 8, build_id="03" * 8)
        b = SimpleNamespace(
            before=before,
            after=after,
            files=files,
            data=data,
            original=bytes(data),
            writes=[],
            resets=[],
            calls=[],
            corrupt=None,
            size=inst.SIZE[target],
            reply=f"@MODE 1 {MAC} {'12' * 8} csi {'04' * 32} {'05' * 32} valid 1 -\n".encode(),
        )

        def info(board):
            b.calls.append(board)
            return after if b.resets else before

        def send(raw):
            assert raw == (b"\nMINFO\n" if target == "s31" else b"MINFO\n")
            return len(raw)

        def write(esp, chunks, **kwargs):
            ((at, raw),) = chunks
            b.writes.append(at)
            data[at : at + len(raw)] = raw
            if b.corrupt is not None:
                data[b.corrupt] ^= 1

        port = SimpleNamespace(
            write=send, readline=lambda _: b.reply, close=lambda: None
        )
        rom = SimpleNamespace(
            CHIP_NAME="esp32-" + target,
            read_mac=lambda: bytes.fromhex(MAC),
            get_secure_boot_enabled=lambda: False,
            get_flash_encryption_enabled=lambda: False,
            change_baud=lambda _: None,
        )
        tool = SimpleNamespace(
            detect_chip=lambda *a, **kw: nullcontext(rom),
            attach_flash=lambda _: None,
            detect_flash_size=lambda _: b.size,
            run_stub=lambda _: rom,
            write_flash=write,
            read_flash=lambda esp, at, n, **kw: data[at : at + n],
            reset_chip=b.resets.append,
        )
        monkeypatch.setitem(sys.modules, "esptool", tool)
        monkeypatch.setattr(inst, "info", info)
        monkeypatch.setattr(inst, "verify_usb", lambda _: None)
        monkeypatch.setattr(inst, "open_port", lambda *a: port)
        monkeypatch.setattr(restore.time, "sleep", lambda _: None)
        return b

    return prepare


def test_no_abbreviated_install_flag(bench):
    b = bench("c5")
    sys.argv.append("--inst")
    with pytest.raises(SystemExit):
        restore.main()
    assert not b.calls and not b.writes


@pytest.mark.parametrize("target", ["c5", "s31"])
def test_dry_then_install(bench, capsys, target):
    b = bench(target)
    restore.main()
    assert json.loads(capsys.readouterr().out)["dry_run"]
    assert not b.calls and not b.writes
    sys.argv.append("--install")
    restore.main()
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["success"] and report["build_id"] == "03" * 8
    assert report["previous_boot_id"] == "10" * 8 and report["boot_id"] == "11" * 8
    assert b.writes == [0x210000, 0x10000, 0x410000]
    assert len(b.resets) == 1
    expected = bytearray(b.original)
    expected[0x10000:0x10100] = image(3)
    expected[0x210000:0x210100] = image(2)
    expected[0x410000:0x412000] = inst.initial_ota()
    assert b.data == expected


@pytest.mark.parametrize("case", ["csi", "iq", "field", "offset", "partition"])
def test_reject_unpinned_or_wrong_address_before_uart(bench, case):
    b = bench("c5")
    sys.argv.append("--install")
    if case == "offset":
        args = b.files["field"].with_name("flasher_args.json")
        args.write_text(args.read_text().replace("0x10000", "0x20000"))
    elif case == "partition":
        (b.files["iq"].parent / "partition_table/partition-table.bin").write_bytes(
            b"other"
        )
    else:
        b.files[case].write_bytes(image(7))
    with pytest.raises(ValueError):
        restore.main()
    assert not b.calls and not b.writes


@pytest.mark.parametrize(
    "case",
    [
        "mac",
        "busy",
        "old",
        "mode_busy",
        "iq",
        "pending",
        "capacity",
        "table",
        "table_tail",
        "csi_elf",
        "iq_elf",
    ],
)
def test_ineligible_boards_unchanged(bench, case):
    b = bench("s31")
    sys.argv.append("--install")
    if case == "mac":
        b.before["physical_id"] = "00" * 6
    elif case == "busy":
        b.before["idle"] = False
    elif case == "old":
        b.before["firmware"] = "0.5.0"
    elif case == "mode_busy":
        b.reply = b.reply.replace(b"valid 1", b"valid 0")
    elif case == "iq":
        b.reply = b.reply.replace(b" csi ", b" iq ")
    elif case == "pending":
        b.reply = b.reply.replace(b" valid ", b" pending ")
    elif case == "capacity":
        b.size = "4MB"
    else:
        b.data[
            {
                "table": 0x8000,
                "table_tail": 0x8FFF,
                "csi_elf": 0x10000 + 176,
                "iq_elf": 0x210000 + 176,
            }[case]
        ] ^= 1
    with pytest.raises(ValueError):
        restore.main()
    assert not b.writes
    if case in {"iq", "mode_busy", "pending"}:
        assert not b.calls


@pytest.mark.parametrize(
    "at,count", [(0x210000, 1), (0x10000, 2), (0x410000, 3), (0x9000, 3), (0x412000, 3)]
)
def test_corruption_or_incomplete_install_never_reports_success(bench, at, count):
    b = bench("c5")
    b.corrupt = at
    sys.argv.append("--install")
    with pytest.raises(RuntimeError):
        restore.main()
    assert len(b.writes) == count and len(b.resets) == 1


@pytest.mark.parametrize(
    "key", ["boot_id", "build_id", "firmware", "physical_id", "idle"]
)
def test_post_reset_requires_verified_field_identity(bench, key):
    b = bench("c5")
    b.after[key] = {"physical_id": "00" * 6, "idle": False}.get(key, b.before[key])
    sys.argv.append("--install")
    with pytest.raises(RuntimeError, match="重启验证"):
        restore.main()
