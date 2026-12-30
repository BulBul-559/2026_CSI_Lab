"""End-to-end temporary listening against simulated image and UART resets."""

import json
import zlib
from contextlib import closing
from threading import Event
from types import SimpleNamespace

import pytest

from csi_lab.iq_capture import CaptureError, local_adapter
from csi_lab.iq_local import Binding, LocalModes, speed
from csi_lab.iq_modes import ModeService, WiredBinding
from csi_lab.iq_plans import PROFILES
from tools.acceptance.iq_mode import SimulatedDevice


class Bench:
    """Enforce UART rate and state in addition to the production protocol tests."""

    raw = bytes(range(256)) * 1402

    def __init__(self, path, model):
        self.model = model
        self.device = SimulatedDevice("020000000000")
        self.profile = PROFILES[f"{model.lower()}-iq8-20m-179456"]
        self.center = self.profile["center_hz"][-1]
        self.mac = self.device.mac
        self.approvals = path / "approved.json"
        self.profile_entry = {
            "physical_id": self.mac,
            "profile": self.profile["id"],
            "iq_elf": self.device.iq_elf,
            "center_hz": self.center,
            "order": "QI",
        }
        self.saved_profiles(self.profile_entry)
        board = Binding(
            model=model,
            mac=self.mac,
            serial="demo",
            csi_elf=self.device.csi_elf,
            iq_elf=self.device.iq_elf,
        )
        vid, pid = (0x1A86, 0x55D3) if model == "C5" else (0x10C4, 0xEA60)
        port = SimpleNamespace(
            device="COM-lab", serial_number=board.serial, vid=vid, pid=pid
        )
        local = LocalModes([board], ports=lambda: [port], opener=self.open)
        self.modes = ModeService(
            None, local, {self.mac: WiredBinding(model, board.csi_elf, board.iq_elf)}
        )
        self.permit = True
        self.lease = True
        self.adapter = local_adapter(
            self.modes,
            self.approvals,
            authorized=lambda: self.permit,
            owns_lease=lambda: self.lease,
        )
        self.stop = Event()
        self.commands = []
        self.rx_buffers = []
        self.opened = 0
        self.closed = 0
        self.corrupt = False
        self.disconnect = False
        self.revoke_after = None

    def saved_profiles(self, *entries):
        self.approvals.write_text(
            json.dumps({"schema_version": 1, "profiles": entries})
        )

    def check(self):
        return self.adapter.preflight(
            {"physical_id": self.mac, "model": self.model}, self.profile, self.center
        )

    def open(self, port, baud):
        assert port == "COM-lab"
        self.baud = baud
        self.opened += 1
        return self

    def close(self):
        self.closed += 1

    def set_buffer_size(self, *, rx_size):
        self.rx_buffers.append((self.baud, rx_size))

    def write(self, line):
        cmd = line.decode("ascii").strip()
        if self.baud != speed(self.model, self.device.running):
            assert cmd == "MINFO"
            self.pending = b""
            return len(line)
        self.commands.append(cmd.split()[0])
        if cmd.startswith("M"):
            reply = self.device.handle(cmd.split(), 0)
        else:
            assert self.device.running == "iq" and self.device.state == "valid"
            if cmd.startswith("SYNC "):
                reply = cmd
            elif cmd == "INFO":
                reply = (
                    "C5SDR 6 burst 16380"
                    if self.model == "C5"
                    else "S31SNAP 2462000000 20000000 8257536"
                )
            elif cmd == f"FREQ {self.center // 1_000_000}":
                reply = "OK"
            else:
                self.offset = 0
                crc = f"{zlib.crc32(self.raw) ^ int(self.corrupt):08x}"
                if self.model == "C5":
                    assert cmd == "IQ8CHAINLONG 179456 1797 8576 7424"
                    reply = (
                        "IQ8CHAIN 179456 step 25 ready 47011 64554 dma 64552 stop 179456 cycles 2153591 "
                        f"missing 0 check 1 signature 1 primed 0 staged 1 1600 14 2304 status ESP_OK crc {crc}"
                    )
                else:
                    assert cmd == "REC 179456 1"
                    reply = f"DATA 179456 {crc} 90 1 8972 179454"
        self.pending = (reply + "\n").encode()
        return len(line)

    def readline(self, size):
        assert len(self.pending) <= size
        if self.revoke_after and self.commands[-2:] == self.revoke_after:
            self.permit = False
        return self.pending

    def read_until(self, delimiter, size):
        assert delimiter == b"\n"
        return self.readline(size)

    def read(self, size):
        if self.disconnect and self.offset:
            raise OSError("lost")
        data = self.raw[self.offset : self.offset + size]
        self.offset += len(data)
        return data


@pytest.fixture
def lab(tmp_path, request):
    bench = Bench(tmp_path, getattr(request, "param", "C5"))
    with closing(bench.modes):
        yield bench
    assert bench.opened == bench.closed


def test_approval_is_local_and_exact(lab):
    assert local_adapter(lab.modes, None, authorized=lambda: True) is None
    entry = lab.profile_entry
    for entries in (
        [entry, entry],
        [{**entry, "physical_id": "f" * 12}],
        [{**entry, "iq_elf": "b" * 64}],
        [{**entry, "center_hz": 2_413_000_000}],
        [{**entry, "order": "unknown"}],
    ):
        lab.saved_profiles(*entries)
        with pytest.raises(ValueError):
            local_adapter(lab.modes, lab.approvals, authorized=lambda: True)
    lab.center = 2_462_000_000
    with pytest.raises(CaptureError):
        lab.check()
    assert not lab.commands


def test_same_board_requires_distinct_qualification_per_frequency(lab):
    entry = lab.profile_entry
    lab.saved_profiles(entry, {**entry, "center_hz": 2_412_000_000})
    lab.adapter = local_adapter(lab.modes, lab.approvals, authorized=lambda: True)
    assert set(lab.adapter.choices()) == {
        (lab.mac, entry["profile"], hz) for hz in (2_412_000_000, 5_785_000_000)
    }
    lab.center = 2_437_000_000
    with pytest.raises(CaptureError):
        lab.check()
    assert not lab.commands
    for hz in (2_412_000_000, 5_785_000_000):
        lab.center = hz
        raw, meta = lab.adapter.capture(lab.check(), lab.stop)
        assert meta["center_hz"] == hz and raw == lab.raw


def test_read_only_check_then_stale_or_unauthorized(lab):
    lab.permit = False
    check = lab.check()
    assert lab.commands == ["MINFO"]
    assert not check["order_verified"] and not check["silence_verified"]
    with pytest.raises(CaptureError, match="未经授权"):
        lab.adapter.capture(check, lab.stop)
    lab.permit = True
    lab.device.boots += 1
    with pytest.raises(CaptureError, match="预检以来"):
        lab.adapter.capture(check, lab.stop)
    assert lab.commands == ["MINFO"] * 2


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_one_switch_per_batch_with_verified_payloads(lab):
    check = lab.check()
    assert not lab.rx_buffers
    results = list(lab.adapter.batch(check, lab.stop, 2))
    assert lab.rx_buffers == [(speed(lab.model, "iq"), 1024 * 1024)] * 2
    assert lab.device.running == "csi" and lab.device.boots == 3
    assert lab.commands.count("MCOMMIT") == 2
    assert lab.commands.count("REC" if lab.model == "S31" else "IQ8CHAINLONG") == 2
    for i, (raw, meta) in enumerate(results, 1):
        assert raw == lab.raw
        assert meta["verified"] and meta["quality"] and meta["receipt"]
        assert (
            meta["original_boot_id"] == check["boot_id"]
            and meta["original_application"] == "csi"
        )
        assert meta["boot_id"] == "0000000000000002" and meta["application"] == "iq"
        assert meta["round"] == i
        assert "serial" not in json.dumps(meta, allow_nan=False)
    assert results[-1][1]["recovery"] == "confirmed"
    assert results[-1][1]["restored_boot_id"] == lab.device.boot


def test_no_rx_queue_hook_on_other_platforms(lab):
    lab.set_buffer_size = None
    raw, meta = lab.adapter.capture(lab.check(), lab.stop)
    assert raw == lab.raw and meta["verified"]


def test_rx_queue_setup_error_releases_port_before_trigger(lab):
    def fail(**kwargs):
        raise OSError("RX queue failed")

    lab.set_buffer_size = fail
    with pytest.raises(CaptureError, match="RX queue failed") as error:
        lab.adapter.capture(lab.check(), lab.stop)
    assert not error.value.meta["trigger_requested"]
    assert "IQ8CHAINLONG" not in lab.commands
    assert lab.closed == lab.opened


def test_already_in_iq_does_not_reboot(lab):
    lab.device.running = "iq"
    raw, meta = lab.adapter.capture(lab.check(), lab.stop)
    assert raw == lab.raw and meta["recovery"] == "not_needed"
    assert meta["boot_id"] == lab.device.boot and lab.device.boots == 1
    assert "MCOMMIT" not in lab.commands


def test_closing_without_ack_leaves_iq_and_disallows_another_check(lab):
    with closing(lab.adapter.batch(lab.check(), lab.stop, 2)) as batch:
        next(batch)
        with pytest.raises(CaptureError, match="正在执行"):
            lab.check()
    assert lab.check()["application"] == "iq"
    assert lab.device.boots == 2


@pytest.mark.parametrize("lease", [True, False])
def test_stop_between_segments_only_restores_when_still_owner(lab, lease):
    with closing(lab.adapter.batch(lab.check(), lab.stop, 2)) as batch:
        next(batch)
        lab.stop.set()
        lab.permit = False
        lab.lease = lease
        with pytest.raises(CaptureError) as error:
            next(batch)
    assert lab.commands.count("IQ8CHAINLONG") == 1
    assert lab.device.running == ("csi" if lease else "iq")
    assert error.value.meta["recovery"] == ("confirmed" if lease else "isolated")


def test_final_auth_check_runs_after_last_identity_reply_before_trigger(lab):
    lab.revoke_after = ["FREQ", "MINFO"]
    with pytest.raises(CaptureError, match="授权") as error:
        lab.adapter.capture(lab.check(), lab.stop)
    assert not error.value.raw
    assert not error.value.meta["trigger_requested"]
    assert "IQ8CHAINLONG" not in lab.commands and lab.device.running == "iq"


@pytest.mark.parametrize("fault,count", [("corrupt", 358912), ("disconnect", 65536)])
def test_read_failure_preserves_bytes_without_automatic_switch(lab, fault, count):
    setattr(lab, fault, True)
    with pytest.raises(CaptureError) as error:
        list(lab.adapter.batch(lab.check(), lab.stop, 2))
    assert error.value.raw == lab.raw[:count]
    assert error.value.meta["recovery"] == "isolated"
    assert error.value.meta["bytes_received"] == count
    assert error.value.meta["trigger_requested"]
    assert lab.device.running == "iq"
    assert lab.commands.count("IQ8CHAINLONG") == 1


def test_recovery_requires_unchanged_boot(lab):
    with closing(lab.adapter.batch(lab.check(), lab.stop, 1)) as batch:
        next(batch)
        lab.device.boots += 1
        with pytest.raises(CaptureError, match="MODE_BOOT_CHANGED"):
            next(batch)
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1


def test_approved_board_lost_between_rounds(lab):
    with closing(lab.adapter.batch(lab.check(), lab.stop, 2)) as batch:
        next(batch)
        lab.modes.transport.ports = list
        with pytest.raises(CaptureError, match="MODE_PATH_LOST") as error:
            next(batch)
    assert error.value.meta["round"] == 2
    assert error.value.meta["recovery"] == "isolated"
    assert not error.value.meta["trigger_requested"]
    assert lab.device.running == "iq" and lab.commands.count("IQ8CHAINLONG") == 1


def test_observation_recovers_raw_bytes_if_return_to_csi_is_blocked(lab):
    lab.lease = False
    with pytest.raises(CaptureError, match="租约失效") as error:
        lab.adapter.capture(lab.check(), lab.stop)
    assert error.value.meta["verified"] and error.value.meta["recovery"] == "isolated"
    assert error.value.raw == lab.raw and lab.device.running == "iq"


def test_failed_mode_prep_never_triggers(lab):
    lab.device.faults.add("reject_prep")
    with pytest.raises(CaptureError, match="PREP_FAILED"):
        lab.adapter.capture(lab.check(), lab.stop)
    assert "MCOMMIT" not in lab.commands and "IQ8CHAINLONG" not in lab.commands
    assert lab.device.running == "csi"
