"""Quiet three-UART setup, including real framing, authorization and rollback code."""

import json
from contextlib import closing
from uuid import UUID, uuid4

import pytest
from test_iq_anchor import Board

from csi_lab import iq_capture_anchor as anchor
from csi_lab.hardware.port_guard import PortGuard
from csi_lab.iq_local import Binding, LocalModes, speed
from csi_lab.iq_modes import ModeService, WiredBinding
from csi_lab.iq_schedule import BenchDocument, BenchPlan
from tools.acceptance.iq_mode import SimulatedDevice


class Port(Board):
    def __init__(self, index, model, lab):
        super().__init__(index)
        self.lab = lab
        self.model = model
        csi, iq, reset = anchor.QUIET[model]
        self.device = SimulatedDevice(self.mac, csi_elf=csi, iq_elf=iq)
        self.board = Binding(
            model=model,
            serial=f"test{index}",
            mac=self.mac,
            csi_elf=csi,
            iq_elf=iq,
            iq_reset=reset,
        )
        self.serial_number = self.board.serial
        self.vid, self.pid = (0x1A86, 0x55D3) if model == "C5" else (0x10C4, 0xEA60)
        self.ready = "@IREADY OK 0 11 0 34700 0 0 0 71 0 1 NONE 0"
        self.status = "@ISTAT 0 idle 0 0 0 - home"
        self.count = 0
        self.receive_buffer = 0
        if model == "S31":
            self.reply = f"DATA 179456 {self.crc} 90 1 8973 179454"

    @property
    def in_waiting(self):
        if self.error == "revoke":
            self.lab.authorized = False
        return 0

    @in_waiting.setter
    def in_waiting(self, _):
        pass

    def set_buffer_size(self, *, rx_size):
        self.receive_buffer = rx_size

    def write(self, raw):
        assert self.lab.local.lock.file is not None
        cmd, *args = raw.decode().split()
        self.lab.history.append((self.mac, cmd))
        self.boot = self.device.boot
        if self.baud != speed(self.model, self.device.running):
            assert cmd == "MINFO"
            self.pending = b""
            return len(raw)
        if cmd.startswith("M"):
            reply = self.device.handle([cmd, *args], 0)
        elif cmd == "IREADY":
            reply = self.ready
        elif cmd == "ISTAT" and "IGO" not in self.calls:
            reply = self.status
        elif cmd == "ILAT":
            i = int(args[0])
            start = [0, 51000, 52000, 53500, 54500, 57000][i]
            if i and "IPREPC" in self.calls:
                start += 120
            reply = f"@ILAT 1 {i} {start} {start + 90} {start + 120}"
        else:
            if cmd in ("IPREP", "IPREPC", "IGO", "IARM"):
                assert self.lab.reserved and self.lab.authorized and self.lab.owner
            size = super().write(raw)
            if cmd == "IARM":
                self.pending = self.pending.replace(
                    b"200000 CSI", f"{150000 + self.arm_delay} CSI".encode()
                )
            return size
        self.pending = (reply + "\n").encode()
        return len(raw)

    def readline(self, size):
        return self.pending[:size]

    def read(self, size):
        if self.error == "partial" and self.offset:
            raise OSError("DRIVER PATH")
        return super().read(size)


class Lab:
    def __init__(self, models):
        self.authorized = self.owner = True
        self.history, self.reserved, self.saved = [], [], []
        self.tx, self.a, self.b = ports = [
            Port(i, m, self) for i, m in enumerate(models)
        ]
        self.a.go = self.b.go = self.tx.go
        self.local = LocalModes(
            [p.board for p in ports], ports=lambda: ports, opener=self.open
        )
        self.local.lock = PortGuard(str(uuid4()))
        self.modes = ModeService(
            None,
            self.local,
            {
                p.mac: WiredBinding(p.model, p.board.csi_elf, p.board.iq_elf)
                for p in ports
            },
        )
        self.adapter = anchor.AnchorAdapter(self.modes)
        sites = [
            {
                "mac": p.mac,
                "site_id": str(uuid4()),
                "code": f"site{i}",
                "planned_xyz_m": [0.0, float(i), 1.0],
                "reference": "floor",
            }
            for i, p in enumerate(ports)
        ]
        mixed = models[0] == "C5"
        params = (
            {
                "tx_origin": "reference_callback",
                "tx_model": "C5",
                "rx_models": list(models[1:]),
            }
            if mixed
            else {}
        )
        self.doc = BenchDocument.model_validate(
            BenchPlan(
                schema_version="iq-station/1",
                plan_version_id=str(uuid4()),
                plan_hash="a" * 64,
                station_id=str(uuid4()),
                ordinal=1,
                tx=sites[0],
                rx=[dict(site, role=f"R{i}") for i, site in enumerate(sites[1:], 1)],
                center_hz=2462000000,
                sample_count=179456,
                rx_lead_us=100 if mixed else 500,
                slots_us=[2000, 4500],
                required="same_event",
                **params,
            ).document()
        )
        self.run_id = str(uuid4())

    def open(self, device, baud):
        assert self.local.lock.file is not None
        port = next(p for p in (self.tx, self.a, self.b) if p.device is device)
        port.baud = baud
        return port

    def reserve(self, report):
        assert not self.reserved and not self.tx.calls
        assert all(r["status"] == "confirmed" for r in report["switch"].values())
        self.reserved.append(json.loads(json.dumps(report)))

    def save(self, report, payloads):
        assert len(self.reserved) == 1 and not self.saved
        assert self.a.device.running == self.b.device.running == "iq"
        assert not report["storage_confirmed"] and not report["restored"]
        self.saved.append((json.loads(json.dumps(report)), payloads))

    def execute(self, initial=None, **overrides):
        options = {
            "run_id": self.run_id,
            "authorized": lambda: self.authorized,
            "owns_lease": lambda: self.owner,
            "reserve": self.reserve,
            "save": self.save,
        }
        if initial is None:
            initial = self.adapter.check(self.doc)
        return self.adapter.execute(self.doc, initial, **(options | overrides))

    def close(self):
        self.modes.close()
        assert self.local.lock.file is None


@pytest.fixture
def lab():
    with closing(Lab(("S31", "C5", "C5"))) as instance:
        yield instance


@pytest.mark.parametrize(
    "models", [("S31", "C5", "C5"), ("C5", "S31", "C5"), ("C5", "C5", "S31")]
)
def test_end_to_end(models):
    with closing(Lab(models)) as rig:
        assert rig.adapter.supports(rig.doc) and not rig.history
        initial = json.loads(json.dumps(rig.adapter.check(rig.doc)))
        assert initial == rig.adapter.check(rig.doc)
        assert {cmd for _, cmd in rig.history} == (
            {"MINFO", "ISTAT"} | ({"IREADY"} if models[0] == "C5" else set())
        )
        report = rig.execute(initial)
        assert (
            report["restored"]
            and report["storage_confirmed"]
            and not report.get("error")
        ), report
        assert "recovery_deferred" not in report
        round_ = report["round"]
        assert round_["run_id"] == UUID(rig.run_id).hex and round_["round_no"] == 1
        assert round_["plan_hash"] == anchor.fingerprint(initial["plan"])
        assert (
            round_["trigger_verified"]
            and not round_["same_event_verified"]
            and not round_["aligned"]
        )
        assert len(round_["tx_latency"]) == 6 and rig.tx.tag not in json.dumps(report)
        assert rig.tx.calls.count("IGO") == 1
        assert rig.tx.calls.count("IPREP" if models[0] == "S31" else "IPREPC") == 1
        for p in (rig.a, rig.b):
            assert p.calls.count("IARM") == 1 and p.device.running == "csi"
            assert p.receive_buffer >= len(p.raw)
            assert rig.saved[0][1][p.mac] == p.raw
            item = round_["receivers"][p.mac]
            assert item["verified"] and item["sha256"] == item["payload_sha256"]
            assert item["board"] == p.model and "raw" not in item
        with pytest.raises(PermissionError):
            rig.execute(initial)
        assert rig.tx.calls.count("IGO") == 1


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("iq_elf", "f" * 64),
        ("csi_elf", "1" * 64),
        ("iq_reset", "software"),
        ("bridge", True),
    ],
)
def test_no_io_on_nonquiet_configuration(lab, attribute, value):
    setattr(lab.tx.board, attribute, value)
    assert not lab.adapter.supports(lab.doc)
    with pytest.raises(ValueError):
        lab.adapter.check(lab.doc)
    assert not lab.history


def test_c5_not_ready():
    with closing(Lab(("C5", "S31", "C5"))) as rig:
        rig.tx.ready = rig.tx.ready.replace("OK", "BUSY")
        with pytest.raises(ValueError, match="BUSY"):
            rig.adapter.check(rig.doc)
        assert all(cmd in ("MINFO", "ISTAT", "IREADY") for _, cmd in rig.history)


@pytest.mark.parametrize("change", ["boot", "round", "authorization", "owner", "plan"])
def test_no_switch_if_preflight_changed(lab, change):
    initial = lab.adapter.check(lab.doc)
    if change == "boot":
        lab.a.device.boots += 1
    elif change == "round":
        lab.tx.status = "@ISTAT 1 done 6 6 6 - home"
    elif change == "plan":
        initial["plan"]["rx"].reverse()
    elif change == "authorization":
        lab.authorized = False
    else:
        lab.owner = False
    with pytest.raises(PermissionError):
        lab.execute(initial)
    assert not lab.reserved and all(cmd in ("MINFO", "ISTAT") for _, cmd in lab.history)


def test_revoke_while_driver_is_checked(lab):
    lab.b.error = "revoke"
    report = lab.execute()
    assert "IGO" not in lab.tx.calls and lab.tx.calls.count("ISTOP") == 1
    assert report["error"] and not report["round"]["sent"]


def test_save_partial_even_if_one_lane_fails(lab):
    lab.b.error = "partial"
    report = lab.execute()
    assert 0 < lab.b.offset < len(lab.b.raw)
    assert lab.saved[0][1] == {
        lab.a.mac: lab.a.raw,
        lab.b.mac: lab.b.raw[: lab.b.offset],
    }
    assert (
        report["error"]
        and report["storage_confirmed"]
        and not report["round"]["trigger_verified"]
    )
    assert "DRIVER PATH" not in json.dumps(report)
    assert lab.tx.calls.count("IGO") == 1


@pytest.mark.parametrize("fault", ["lost", "storage", "owner", "home", "reboot"])
def test_uncertainty_isolates_without_losing_either_payload(lab, fault):
    if fault in ("lost", "home"):
        lab.tx.error = fault

    def save(report, payloads):
        lab.save(report, payloads)
        if fault == "storage":
            raise OSError("no space")
        if fault == "owner":
            lab.owner = False
        if fault == "reboot":
            lab.a.device.boots += 1

    report = lab.execute(save=save)
    assert lab.tx.calls.count("IGO") == 1
    assert lab.saved[0][1] == {lab.a.mac: lab.a.raw, lab.b.mac: lab.b.raw}
    assert not report["restored"] and report["recovery_deferred"] and report["error"]
    assert lab.a.device.running == lab.b.device.running == "iq"


def test_no_transmit_before_persisted_reservation(lab):
    def fail(_):
        raise OSError("checkpoint failed")

    report = lab.execute(reserve=fail)
    assert report["error"] and report["restored"]
    assert not lab.tx.calls and not lab.saved
