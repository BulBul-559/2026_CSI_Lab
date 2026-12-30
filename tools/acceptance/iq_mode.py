"""In-memory mode transaction rehearsal. No serial, firmware or user data."""

import json
from dataclasses import dataclass, field

from csi_lab.hardware.iq_mode import ModeTarget, ModeTransaction


@dataclass
class SimulatedDevice:
    mac: str
    running: str = "csi"
    csi_elf: str = "c" * 64
    iq_elf: str = "a" * 64
    boots: int = 1
    state: str = "valid"
    idle: bool = True
    last_op: str = "-"
    generation: int = 0
    pending: tuple | None = None
    faults: set[str] = field(default_factory=set)

    @property
    def boot(self):
        return f"{self.boots:016x}"

    def target(self, app, **options):
        return ModeTarget(
            self.mac, self.boot, app, self.csi_elf, self.iq_elf, **options
        )

    def info(self):
        current, other = (
            (self.csi_elf, self.iq_elf)
            if self.running == "csi"
            else (self.iq_elf, self.csi_elf)
        )
        return f"@MODE 1 {self.mac} {self.boot} {self.running} {current} {other} {self.state} {int(self.idle)} {self.last_op}"

    def handle(self, parts, clock):
        if self.boots > 1 and "lost_path" in self.faults:
            raise TimeoutError("no route")
        if parts == ["MINFO"]:
            return self.info()
        action, op, boot, *args, mac = parts
        if mac != self.mac or boot != self.boot:
            return "@ERR STALE"
        if action == "MPREP":
            target, elf, ttl, gen = args
            if (
                "reject_prep" in self.faults
                or self.pending
                or not self.idle
                or self.state != "valid"
                or self.running == target
                or self.target(target).elf(target) != elf
                or not 1000 <= int(ttl) <= 30000
                or int(gen) < self.generation
            ):
                return "@ERR PREP_FAILED"
            self.generation = int(gen)
            self.pending = (op, target, clock + int(ttl) / 1000)
            if "prep_ack" in self.faults:
                raise TimeoutError("lost PREP ACK")
            return f"@PREP {op}"
        if action == "MABORT":
            if not self.pending or self.pending[0] != op:
                return "@ERR STALE"
            self.pending = None
            return f"@ABORT {op}"
        if action == "MCOMMIT":
            if not self.pending or self.pending[0] != op or self.pending[2] <= clock:
                return "@ERR NOT_PREPARED"
            if "commit_request" in self.faults:
                raise TimeoutError("lost request")
            self.boots += 1
            self.generation = 0
            self.last_op = op
            self.running = self.pending[1]
            self.state = "pending"
            self.pending = None
            if "power_loss" in self.faults:
                self.boots += 1
                self.running = "csi" if self.running == "iq" else "iq"
                self.state = "valid"
            if "commit_ack" in self.faults:
                raise TimeoutError("lost COMMIT ACK")
            return f"@COMMIT {op}"
        if action == "MCONFIRM" and self.state == "pending" and self.last_op == op:
            if "confirm_request" in self.faults:
                raise TimeoutError("lost request")
            self.state = "valid"
            if "confirm_ack" in self.faults:
                raise TimeoutError("lost CONFIRM ACK")
            return f"@CONFIRM {op}"
        return "@ERR UNSUPPORTED"


class SimulatedWire:
    def __init__(self, count=1):
        self.devices = [SimulatedDevice(f"02000000{i:04x}") for i in range(count)]
        self.ports = {b.mac: b for b in self.devices}
        self.messages = []
        self.now = 0.0
        self.authorized = True

    def advance(self, seconds):
        self.now += seconds

    def exchange(self, mac, request, timeout_s):
        assert (
            0 < timeout_s <= 1 and request.endswith(b"\n") and request.count(b"\n") == 1
        )
        parts = request.decode("ascii").strip().split()
        self.messages.append((mac, parts))
        reply = self.ports[mac].handle(parts, self.now)
        return (reply + "\n").encode("ascii")

    def transaction(self, generation=1, **kwargs):
        return ModeTransaction(
            self,
            generation=generation,
            authorized=lambda: self.authorized,
            clock=lambda: self.now,
            wait=self.advance,
            **kwargs,
        )


def main():
    wire = SimulatedWire(2)
    completed = 0
    for generation in range(1, 21):
        txn = wire.transaction(generation)
        targets = [d.target("iq") for d in wire.devices]
        changed = txn.switch(targets)
        txn.switch(targets)
        recovered = txn.restore()
        if (
            all(r.success for r in changed.values())
            and len(recovered) == len(targets)
            and all(r.success for r in recovered.values())
        ):
            completed += 1
    failures = {}
    for fault in (
        "prep_ack",
        "commit_ack",
        "confirm_ack",
        "lost_path",
        "power_loss",
        "commit_request",
        "confirm_request",
    ):
        link = SimulatedWire()
        board = link.devices[0]
        board.faults.add(fault)
        result = link.transaction().switch([board.target("iq")])[board.mac]
        failures[fault] = result.status
    print(
        json.dumps(
            {
                "source": "synthetic",
                "hardware_verified": False,
                "dual_device_round_trips": completed,
                "boots_per_device": [d.boots - 1 for d in wire.devices],
                "faults": failures,
            },
            indent=2,
        )
    )
    if (
        completed != 20
        or any(d.boots != 41 for d in wire.devices)
        or failures
        != {
            "prep_ack": "aborted",
            "commit_ack": "confirmed",
            "confirm_ack": "confirmed",
            "lost_path": "isolated",
            "power_loss": "rolled_back",
            "commit_request": "isolated",
            "confirm_request": "isolated",
        }
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
