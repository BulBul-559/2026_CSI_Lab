"""C5 B never has a serial transport. All mode and IQ traffic uses a mock A."""

import json
import struct
import time
import zlib
from types import SimpleNamespace

import pytest
from test_iq_air_window_host import Windows
from test_iq_bridge import EPOCH, Relay

from csi_lab.hardware.iq_blocks import BlockAssembler
from tools.acceptance import iq_remote as remote


def _write(path, value):
    path.write_bytes(json.dumps(value).encode())


def _read(path):
    return json.loads(path.read_bytes())


class RemoteWindows(Windows):
    """Remote-only end loss at the same offset as the first bench incident."""

    def reply(self, cmd, board):
        response = super().reply(cmd, board)
        first, mask = self.sent[-1]
        if first != 1568 or not self.fault.startswith("noend_"):
            return response
        frame_size = 36 + 160
        if self.fault == "noend_conflict" and mask == 0x00FF:
            # Valid CRC, but one byte differs from a previously received D.
            record = self.waiting
            record[36] ^= 1
            crc = zlib.crc32(record[:32] + record[36:frame_size])
            struct.pack_into("<I", record, 32, crc)
        if mask != 0xFFFF and self.fault != "noend_persistent":
            return response
        fields = response.split()
        fields[-1] = "NOEND"
        if self.fault == "noend_first":
            del self.waiting[frame_size:]
            fields[-3:-1] = ["0001", str(frame_size)]
        elif self.fault == "noend_short":
            self.waiting.pop()
        elif self.fault == "noend_wrong":
            self.waiting[4] ^= 1
        elif self.fault == "noend_crc":
            self.waiting[36] ^= 1
        return " ".join(fields)


class RemoteBench(Relay):
    def __init__(self, root, monkeypatch, fault=""):
        super().__init__("C5")
        self.fault = fault
        self.blocks = RemoteWindows(fault)
        self.leaf.raw = bytes((13 * k + 4) & 255 for k in range(256)) * 1402
        self.leaf.crc = f"{zlib.crc32(self.leaf.raw):08x}"
        self.status_count = 0
        self.opened = []
        self.holding = False
        self.asleep = False
        self.clock = 0
        # Even an enumerated C5 B cannot be selected by the UART resolver.
        bridge_port = self.local.ports()[0]
        other = SimpleNamespace(
            device="never-open", serial_number="not-the-bridge", vid=0x1A86, pid=0x55D3
        )
        self.ports = lambda: [other, bridge_port]
        self.out = root / "snapshot"
        self.a = root / "bridge.json"
        self.b = root / "leaf.json"
        for path, app in [(self.a, "csi"), (self.b, "iq")]:
            pair = {
                "target": "c5",
                "partition_sha256": remote.iq_dual_build.TABLE_SHA256,
                "mode_bench": True,
                "radio_group": "b" * 32,
                "mode_group": "b" * 32,
                "air_window": True,
                "remote_snapshot": True,
                "radio_app": app,
                "csi": {
                    "elf_sha256": self.leaf.csi_elf,
                    "commands": ["@LAB ", "@WBR ", "@WERR ", "ERR MODE_ONLY"],
                },
                "iq": {"elf_sha256": self.leaf.iq_elf, "commands": ["ERR MODE_ONLY"]},
            }
            if app == "iq":
                pair.update(
                    retained_bench=True,
                    trace_plan=True,
                    iram_drain=True,
                    priority_plan=True,
                    anchor_ninth_pairs=8640,
                    anchor_tail=remote.iq_dual_build.PRIORITY_TAIL,
                )
                pair["iq"]["commands"] = [
                    "CSI-LAB/REMOTE/LEAF/1",
                    "@WSNAP 1 ",
                    "@WSTAT 1 ",
                    "@WFREE 1 ",
                    "CSI-LAB/IW/LEAF/1",
                    "IHWINDOW ",
                    "ERR IHGET",
                    "@IHOLD 1 ",
                    "@IHCHECK 1 ",
                    "@IHFREE 1 ",
                    "@IFIRST 1 ",
                    "@ITRACE 1 ",
                ]
            else:
                pair["csi"]["commands"] += [
                    "CSI-LAB/REMOTE/BRIDGE/1",
                    "WSNAP ",
                    "WSTAT ",
                    "WFREE ",
                    "CSI-LAB/IW/BRIDGE/1",
                    "@IHWINDOW 1 ",
                    "IHWINDOW ",
                ]
            for role in ("csi", "iq"):
                pair[role]["offset"] = remote.iq_dual_build.SLOTS[role]
                pair[role]["commands"].extend(remote.iq_dual_build.COMMANDS)
            _write(path, pair)
        monkeypatch.setattr(
            remote, "SERIALS", {"private-serial": 0, "not-the-bridge": 1}
        )
        monkeypatch.setattr(remote, "randbelow", lambda n: 0)
        monkeypatch.setattr(remote, "sleep", self.sleep)
        monkeypatch.setattr(remote, "monotonic", lambda: self.clock + time.monotonic())
        self.route = self.link()

    def link(self):
        return remote.link(
            self.cfg, self.leaf.mac, self.a, self.b, ports=self.ports, opener=self.open
        )

    def open(self, name, baud):
        self.opened.append(name)
        return super().open(name, baud)

    def sleep(self, duration):
        if self.asleep:
            assert duration >= 1
            self.asleep = False
        self.clock += duration
        if self.fault == "expired":
            self.clock += 51

    def read_until(self, marker, size):
        assert marker == b"\n"
        return super().readline(size)

    def read(self, n):
        return self.blocks.read(n)

    def expected_run(self):
        return _read(self.out / "before-snapshot.json")["run_id"]

    def check_saved(self):
        saved = _read(self.out / "before-release.json")
        assert (
            saved["storage_confirmed"]
            and saved["readback_verified"]
            and not saved["released"]
        )
        assert saved["transfer"]["confirmed_bytes"] == 358912
        assert (self.out / "wireless.iq8").read_bytes() == self.leaf.raw

    def write(self, raw):
        assert not self.asleep
        if raw == b"MINFO\n":
            return super().write(raw)
        prefix = f"WBR {self.bridge.boot} {self.leaf.mac} "
        assert raw.decode().startswith(prefix) and len(raw) <= 192
        cmd = raw.decode()[len(prefix) :].strip()
        verb, _, args = cmd.partition(" ")
        if verb.startswith("M"):
            assert not self.holding
            return super().write(raw)
        assert self.leaf.running == "iq" and self.leaf.state == "valid"
        self.commands.append(verb)
        if verb == "WSNAP":
            assert not self.holding and self.commands.count(verb) == 1
            self.key = f"{self.leaf.boot} 1 {self.expected_run()}"
            assert args == self.key
            self.asleep = self.holding = True
            self.leaf.idle = False
            line = f"@WSNAP 1 {self.key} ACCEPTED"
        elif verb == "WSTAT":
            assert self.holding and args == self.key
            self.status_count += 1
            crc = self.leaf.crc
            if self.fault == "change" and self.status_count > 1:
                crc = "11223344"
            line = f"@WSTAT 1 {self.key} READY 358912 {crc} {crc} 1"
            if self.fault == "failed":
                line = f"@WSTAT 1 {self.key} FAILED"
            if self.fault == "different_crc":
                line = line.replace(crc, "01234567", 1)
            if self.fault == "signature":
                line = line[:-1] + "0"
            if self.fault == "wrong_boot":
                line = line.replace(self.leaf.boot, self.bridge.boot)
            if self.fault == "size":
                line = line.replace("358912", "358911")
            if self.fault == "challenge" and self.status_count == 1:
                self.reply = b"@WERR CHALLENGE\n"
                return len(raw)
        elif verb == "IHWINDOW":
            assert self.holding and self.status_count
            line = self.blocks.reply(cmd, self.leaf)
            if self.fault == "during":
                self.clock += 51
        elif verb == "WFREE":
            assert (
                self.holding
                and self.commands.count(verb) == 1
                and self.status_count >= 2
            )
            assert args == f"{self.key} {self.leaf.crc} SAVED"
            self.check_saved()
            self.holding = False
            self.leaf.idle = self.fault != "busy"
            line = f"@WFREE 1 {self.key} {self.leaf.crc} RELEASED"
            if self.fault == "bridge_reset":
                self.bridge.boots += 1
            if self.fault == "release_boot":
                self.leaf.boots += 1
            if self.fault == "refuse_restore":
                self.leaf.faults.add("reject_prep")
        else:
            pytest.fail("unexpected operation")
        mac = self.leaf.mac if self.fault != "target" else self.bridge.mac
        self.reply = f"@WBR {mac} {line}\n".encode()
        if self.fault == verb:
            self.reply = b"@WERR UNKNOWN\n"
        return len(raw)

    def ticket(self):
        return remote.preflight(self.route, EPOCH)

    def run(self, ticket=None, out=None):
        ticket = ticket or self.ticket()
        out = out or self.out
        report = remote.execute(self.route, EPOCH, ticket, out, release_saved=True)
        assert report == _read(out / "result.json")
        assert set(self.opened) == {"fake"}
        for path in out.glob("*.json"):
            text = path.read_text(encoding="utf8")
            assert (
                EPOCH not in text
                and ticket not in text
                and "private-serial" not in text
            )
        return report


@pytest.mark.parametrize(
    ("fault", "received", "valid"),
    [("noend_first", 1, 1), ("noend_full", 65535, 65535), ("noend_crc", 65535, 65534)],
)
def test_remote_must_revalidate_every_unclosed_bit(
    tmp_path, monkeypatch, fault, received, valid
):
    bench = RemoteBench(tmp_path, monkeypatch, fault)
    report = bench.run()
    assert report["success"] and report["released"] and report["restored"]
    assert bench.commands.count("WSNAP") == bench.commands.count("WFREE") == 1
    transfer = report["transfer"]
    rows = [row for row in transfer["windows"] if row["first"] == 1568]
    assert rows == [
        {
            "first": 1568,
            "asked": 65535,
            "received": received,
            "valid": valid,
            "state": "NOEND",
        },
        *[
            {
                "first": 1568,
                "asked": mask,
                "received": mask,
                "valid": mask,
                "state": "OK",
            }
            for mask in (0x00FF, 0xFF00)
        ],
    ]
    assert transfer["extra_requests"] == 2 and transfer["repair_blocks"] == 16
    assert (
        transfer["damaged_blocks"]
        == len(transfer["crc_errors"])
        == int(fault == "noend_crc")
    )
    assert len(bench.blocks.sent) == 143 and not bench.blocks.waiting
    assert (bench.out / "wireless.iq8").read_bytes() == bench.leaf.raw


@pytest.mark.parametrize(
    ("fault", "requests"),
    [
        ("noend_persistent", 23),
        ("noend_conflict", 2),
        ("noend_wrong", 1),
        ("noend_short", 1),
    ],
)
def test_remote_noend_cannot_bypass_budget_or_frame_checks(
    tmp_path, monkeypatch, fault, requests
):
    bench = RemoteBench(tmp_path, monkeypatch, fault)
    report = bench.run()
    assert report["stage"] == "windows" and not report["success"] and bench.holding
    assert "WFREE" not in bench.commands and bench.commands.count("WSNAP") == 1
    assert not (bench.out / "wireless.iq8").exists()
    masks = [mask for first, mask in bench.blocks.sent if first == 1568]
    assert len(masks) == requests and bench.blocks.sent[-1][0] == 1568
    if fault == "noend_persistent":
        assert [mask.bit_count() for mask in masks] == [
            16,
            8,
            8,
            *([4] * 4),
            *([1] * 16),
        ]
        assert all(sum(bool(m & (1 << i)) for m in masks) == 4 for i in range(16))
        rows = [row for row in report["transfer"]["windows"] if row["first"] == 1568]
        assert len(rows) == 23 and all(
            row["state"] == "NOEND" and row["valid"] == row["asked"] for row in rows
        )


@pytest.mark.parametrize("fault", ["", "challenge", "loss", "repair", "last"])
def test_only_a_controls_one_wireless_shot_then_verified_release(
    tmp_path, monkeypatch, fault
):
    r = RemoteBench(tmp_path, monkeypatch, fault)
    assert not r.opened
    ticket = r.ticket()
    assert r.commands == ["MINFO"]
    report = r.run(ticket)
    assert report["success"] and report["stage"] == "done" and report["restored"]
    assert report["bridge_before"] == report["bridge_after"]
    assert report["status_before"] == report["status_after"]
    assert (
        report["capture"]["bytes"] == 358912
        and report["capture"]["rate_hz"] == 20_000_000
    )
    assert report["capture"]["channel"] == 11 and report["capture"]["signature"] == 1
    assert (
        report["plan"]["sample_sync_verified"]
        is report["plan"]["silence_verified"]
        is False
    )
    assert report["transfer"]["total_blocks"] == 2244
    assert r.commands.count("WSNAP") == r.commands.count("WFREE") == 1
    assert r.commands.count("WSTAT") == 2 + (fault == "challenge")
    assert r.commands.count("MCOMMIT") == 2 and r.leaf.running == "csi"
    assert r.leaf.boots == 3 and r.bridge.boots == 7
    start = r.commands.index("WSNAP") + 1
    end = r.commands.index("WFREE")
    assert set(r.commands[start:end]) == {"WSTAT", "IHWINDOW"}
    assert r.commands[end + 1] == "MINFO"
    assert _read(r.out / "after-release.json")["released"]
    was = list(r.commands)
    with pytest.raises(FileExistsError):
        r.run(ticket)
    assert was == r.commands
    stale = r.run(ticket, tmp_path / "new")
    assert not stale["success"] and stale["stage"] == "preflight"
    assert r.commands[len(was) :] == ["MINFO"]


@pytest.mark.parametrize(
    "fault",
    [
        "WSNAP",
        "WSTAT",
        "failed",
        "signature",
        "different_crc",
        "size",
        "wrong_boot",
        "target",
        "expired",
        "during",
        "exhaust",
        "noend",
        "old",
        "stale",
        "short",
        "order",
        "conflict",
        "change",
    ],
)
def test_uncertain_capture_never_releases_restarts_or_retries_request(
    tmp_path, monkeypatch, fault
):
    r = RemoteBench(tmp_path, monkeypatch, fault)
    report = r.run()
    assert not report["success"] and report["recovery_deferred"]
    assert not report["released"] and not report["restored"]
    assert r.commands.count("WSNAP") == r.commands.count("MCOMMIT") == 1
    assert "WFREE" not in r.commands and r.leaf.running == "iq" and r.holding
    assert r.commands.count("WSTAT") <= 4
    if fault == "noend":
        assert report["transfer"]["confirmed_bytes"] == 358912
        assert not report["readback_verified"]
        assert (r.out / "wireless.partial").read_bytes() == r.leaf.raw
    if fault == "change":
        assert report["storage_confirmed"] and not report["readback_verified"]
        assert (r.out / "wireless.iq8").read_bytes() == r.leaf.raw


@pytest.mark.parametrize(
    "fault", ["WFREE", "busy", "bridge_reset", "release_boot", "refuse_restore"]
)
def test_no_second_release_or_reboot_after_unconfirmed_terminal_state(
    tmp_path, monkeypatch, fault
):
    r = RemoteBench(tmp_path, monkeypatch, fault)
    report = r.run()
    assert not report["success"] and report["recovery_deferred"]
    assert not report["restored"] and report["readback_verified"]
    assert (
        r.commands.count("WSNAP")
        == r.commands.count("WFREE")
        == r.commands.count("MCOMMIT")
        == 1
    )
    assert r.leaf.running == "iq"
    assert (r.out / "wireless.iq8").read_bytes() == r.leaf.raw
    if fault == "WFREE":
        assert r.commands[-1] == "WFREE" and not report["released"]


@pytest.mark.parametrize(
    "failure",
    [
        "fsync",
        "replace",
        "checkpoint",
        "reservation.json",
        "before-snapshot.json",
        "interrupt",
    ],
)
def test_storage_loss_cannot_acknowledge_board(tmp_path, monkeypatch, failure):
    r = RemoteBench(tmp_path, monkeypatch)
    checkpoint = remote._checkpoint

    def fail(*args):
        raise OSError("private-serial")

    def corrupt(path, report):
        if path.name == "before-release.json":
            if failure == "checkpoint":
                fail()
            if failure == "interrupt":
                raise KeyboardInterrupt
            if failure.endswith(".json"):
                _write(r.out / failure, {})
            else:
                (r.out / "wireless.iq8").write_bytes(b"partial")
        return checkpoint(path, report)

    monkeypatch.setattr(remote, "_checkpoint", corrupt)
    if failure == "fsync":
        monkeypatch.setattr(BlockAssembler, "save", fail)
    result = r.run()
    assert result["stage"] in ("storage", "before_release")
    assert not result["success"] and "WFREE" not in r.commands and r.holding
    if failure == "interrupt":
        assert result["error"] == "INTERRUPTED"


def test_offline_check_uses_actual_paired_manifest_contract(tmp_path, monkeypatch):
    from test_iq_remote_manifest import reports

    r = RemoteBench(tmp_path, monkeypatch)
    for path, role in ((r.a, "csi"), (r.b, "iq")):
        pair = remote.iq_dual_build.check_pair(**reports(role))
        for app in ("csi", "iq"):
            pair[app]["elf_sha256"] = getattr(r.leaf, app + "_elf")
        _write(path, pair)
    r.link()
    assert not r.opened


@pytest.mark.parametrize(
    "mutation", ["epoch", "leaf", "bridge", "new_manifest", "ticket", "release"]
)
def test_invalid_or_stale_authorization_never_sends_mutations(
    tmp_path, monkeypatch, mutation
):
    r = RemoteBench(tmp_path, monkeypatch)
    fp = r.ticket()
    if mutation in ("epoch", "ticket", "release"):
        with pytest.raises(ValueError):
            remote.execute(
                r.route,
                EPOCH + "x" if mutation == "epoch" else EPOCH,
                "" if mutation == "ticket" else fp,
                r.out,
                release_saved=mutation != "release",
            )
        assert not r.out.exists()
    else:
        if mutation == "new_manifest":
            _write(r.b, {**_read(r.b), "extra": 1})
        else:
            getattr(r, mutation).boots += 1
        assert not r.run(fp)["success"]
    assert set(r.commands) == {"MINFO"}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda a, b: a.update(remote_snapshot=False),
        lambda a, b: b.update(sync_bench=True),
        lambda a, b: b.update(mode_group="d" * 32),
        lambda a, b: a.update(radio_group="c" * 32),
        lambda a, b: b.update(retained_bench=False),
        lambda a, b: b.update(radio_app="csi"),
        lambda a, b: a.update(air_window=False),
        lambda a, b: b["iq"].update(elf_sha256="d" * 64),
        lambda a, b: a["csi"]["commands"].remove("WSNAP "),
        lambda a, b: a["iq"]["commands"].append("IHWINDOW "),
        lambda a, b: b["iq"]["commands"].append("@IARM "),
    ],
)
def test_reject_other_images_before_any_probe(tmp_path, monkeypatch, mutate):
    r = RemoteBench(tmp_path, monkeypatch)
    a, b = _read(r.a), _read(r.b)
    mutate(a, b)
    _write(r.a, a)
    _write(r.b, b)
    with pytest.raises(ValueError):
        r.link()
    assert not r.opened


def test_reject_b_serial_and_extra_device(tmp_path, monkeypatch):
    r = RemoteBench(tmp_path, monkeypatch)
    r.cfg.devices[0].serial = "not-the-bridge"
    with pytest.raises(ValueError):
        r.link()
    r.cfg.devices.append(r.cfg.devices[0])
    with pytest.raises(ValueError):
        r.link()
    assert not r.opened


def test_cli_requires_explicit_release_and_new_directory(tmp_path, monkeypatch, capsys):
    r = RemoteBench(tmp_path, monkeypatch)
    bindings = tmp_path / "synthetic.json"
    bindings.write_text(r.cfg.model_dump_json(), encoding="utf8")
    args = [
        str(bindings),
        "--mac",
        r.leaf.mac,
        "--epoch",
        EPOCH,
        "--bridge-report",
        str(r.a),
        "--leaf-report",
        str(r.b),
    ]
    monkeypatch.setattr(remote.iq_bridge, "link", lambda cfg, mac: r.route.local)
    assert remote.main(args) == 0 and not r.opened
    assert json.loads(capsys.readouterr().out)["offline"]
    assert remote.main([*args, "--preflight"]) == 0
    ticket = capsys.readouterr().out.strip()
    request = [*args, "--execute", ticket, "--out", str(r.out)]
    with pytest.raises(SystemExit):
        remote.main(request)
    assert r.commands == ["MINFO"]
    assert remote.main([*request, "--release-saved"]) == 0
    result = capsys.readouterr().out
    assert ticket not in result and r.leaf.mac not in result
    assert json.loads(result)["success"]
