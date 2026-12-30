"""Exercise the dual-slot bench with simulated UART, without physical boards."""

import json
from pathlib import Path

import pytest
from test_iq_capture import lab as lab_fixture

from csi_lab.hardware.iq_mode import ModeError
from csi_lab.hardware.port_guard import PortGuard
from tools.acceptance import iq_dual_build as dual
from tools.acceptance import iq_wired as wired
from tools.acceptance.iq_build_bench import MARKERS

lab = lab_fixture


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_switch_series_same_mode_has_no_side_effects(lab, tmp_path):
    from tools.acceptance.iq_report import summarize

    local = lab.modes.transport
    manifest(lab, tmp_path)
    job = plan(lab, tmp_path)
    out = tmp_path / "series"
    assert wired.switch_trials(local, job, lab.device.boot, out, 3)
    assert lab.commands.count("MCOMMIT") == 6
    assert set(lab.commands) == {"MINFO", "MPREP", "MCOMMIT", "MCONFIRM"}
    stats = summarize([out])["T05_wired"][0]
    assert stats["verified_repeat_trips"] == 3
    assert stats["same_target_repetition_verified"] is True
    assert stats["successful_switch_only_elapsed_s"]["n"] == 3
    target = out / "trip-02/result.json"
    r = json.loads(target.read_bytes())
    r["repeat_iq"]["observed"]["boot"] = "a" * 16
    target.write_text(json.dumps(r))
    stats = summarize([out])["T05_wired"][0]
    assert stats["verified_repeat_trips"] == 2
    assert stats["same_target_repetition_verified"] is False
    for count in (0, 21, True):
        with pytest.raises(ValueError):
            wired.switch_trials(local, job, lab.device.boot, out, count)
    with pytest.raises(ValueError):
        wired.switch_trials(
            local, plan(lab, tmp_path, capture=True), lab.device.boot, out, 1
        )
    assert lab.commands.count("MCOMMIT") == 6


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_core_plan_requires_exact_marker_and_software_reset(lab, tmp_path):
    from tools.acceptance.iq_build_s31_core import IQ_SHA256, MARKER

    p = manifest(lab, tmp_path)
    result = json.loads(p.read_bytes())
    result["s31_core_reset"] = True
    p.write_text(json.dumps(result))
    with pytest.raises(ValueError):
        plan(lab, tmp_path)
    b = lab.modes.transport.boards[lab.mac]
    result["csi"]["commands"].append(MARKER)
    p.write_text(json.dumps(result))
    b.iq_reset = "uart_rts"
    with pytest.raises(ValueError):
        plan(lab, tmp_path, capture=True)
    b.iq_reset = "software"
    with pytest.raises(ValueError):
        plan(lab, tmp_path, capture=True)
    result["iq"]["sha256"] = IQ_SHA256
    p.write_text(json.dumps(result))
    assert plan(lab, tmp_path, capture=True)["s31_core_reset"]
    assert lab.opened == 0


@pytest.mark.parametrize("lab", ["S31"], indirect=True)
def test_short_blocks_requires_enrolled_core_pair_and_explicit_bench(lab, tmp_path):
    from tools.acceptance.iq_blocks_overlay import MARKERS, SHORT_MARKER
    from tools.acceptance.iq_build_s31_core import IQ_SHA256, MARKER

    local = lab.modes.transport
    board = local.boards[lab.mac]
    board.iq_reset = "software"
    path = manifest(lab, tmp_path)
    pair = json.loads(path.read_bytes())
    pair.update(blocks_bench=True, s31_core_reset=True, short_blocks=True)
    pair["csi"]["commands"].append(MARKER)
    pair["iq"]["commands"].extend((*MARKERS, SHORT_MARKER))
    pair["iq"]["sha256"] = "a" * 64

    def check(**changes):
        path.write_text(json.dumps({**pair, **changes}))
        return wired.dual_plan(local, lab.mac, tmp_path, blocks_bench=True)

    assert check()["short_blocks"]
    with pytest.raises(ValueError):
        plan(lab, tmp_path)
    for bad in (
        {"s31_core_reset": False},
        {"short_blocks": 1},
        {"short_blocks": False},
        {"blocks_bench": False},
        {"sync_bench": True},
        {"iq": {**pair["iq"], "sha256": IQ_SHA256}},
        {"iq": {**pair["iq"], "sha256": None}},
        {"iq": {**pair["iq"], "sha256": "abcd"}},
        {"iq": {**pair["iq"], "commands": pair["iq"]["commands"][:-1]}},
        {"iq": {**pair["iq"], "elf_sha256": "0" * 64}},
    ):
        with pytest.raises(ValueError):
            check(**bad)
    board.iq_reset = "uart_rts"
    with pytest.raises(ValueError):
        check()
    assert lab.opened == 0


def manifest(lab, tmp, *, sync=False):
    target = lab.model.lower()
    pair = {"target": target, "partition_sha256": dual.TABLE_SHA256}
    if sync:
        pair["sync_bench"] = True
    for app in ("csi", "iq"):
        commands = dual.COMMANDS + (
            dual.IQ_MARKERS[target] if app == "iq" else ("@LAB ",)
        )
        if sync and (target == "c5" or app == "csi"):
            commands += MARKERS[app]
        pair[app] = {
            "offset": dual.SLOTS[app],
            "elf_sha256": getattr(lab.device, app + "_elf"),
            "commands": commands,
        }
    path = tmp / f"{target}-pair.json"
    path.write_text(json.dumps(pair))
    return path


def plan(lab, tmp, *, capture=False):
    kwargs = {}
    if capture:
        profile = lab.profile["id"] + ("-uart4m" if lab.model == "C5" else "")
        kwargs = {"profile": profile, "center_hz": lab.center, "order": "QI"}
    return wired.dual_plan(lab.modes.transport, lab.mac, tmp, **kwargs)


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
@pytest.mark.parametrize("sync", [True, False])
def test_switch_only_idle_csi_and_back(lab, tmp_path, sync):
    local = lab.modes.transport
    manifest(lab, tmp_path, sync=sync)
    one = plan(lab, tmp_path)
    assert lab.opened == 0
    info = wired.dual_preflight(local, one)
    assert lab.commands == ["MINFO"]
    assert info.boot == lab.device.boot
    out = tmp_path / "attempt"
    result = wired.dual_execute(local, one, info.boot, out)
    assert result["success"] and result["restored"]
    assert result["after"]["boot"] == lab.device.boot != info.boot
    assert result["switch"]["observed"]["running"] == "iq"
    assert result["recovery"]["observed"]["running"] == "csi"
    assert lab.commands.count("MCOMMIT") == 2
    assert set(lab.commands) == {"MINFO", "MPREP", "MCOMMIT", "MCONFIRM"}
    assert not list(out.glob("*.iq8"))
    assert result == json.loads((out / "result.json").read_bytes())
    if sync:
        with pytest.raises(ValueError, match="同步专用"):
            plan(lab, tmp_path, capture=True)


@pytest.mark.parametrize("lab", ["C5", "S31"], indirect=True)
def test_verified_capture_persisted_before_restore(lab, tmp_path, monkeypatch):
    local = lab.modes.transport
    manifest(lab, tmp_path)
    one = plan(lab, tmp_path, capture=True)
    out = tmp_path / "attempt"
    old = lab.write

    def assert_order(request):
        if request.startswith(b"MPREP ") and lab.device.running == "iq":
            assert (out / "capture.iq8").read_bytes() == lab.raw
            assert json.loads((out / "before-recovery.json").read_bytes())[
                "file_verified"
            ]
        return old(request)

    monkeypatch.setattr(lab, "write", assert_order)
    report = wired.dual_execute(local, one, lab.device.boot, out)
    assert report["success"] and report["restored"] and report["file_verified"]
    assert report["capture"]["verified"] and report["capture"]["released"]
    assert report["capture"]["boot"] == report["switch"]["observed"]["boot"]
    assert "usb_serial" not in report["capture"]
    assert not report["order_verified"] and not report["silence_verified"]
    assert report["sync"] == "unknown"
    assert lab.commands.count("MCOMMIT") == 2
    assert lab.commands.count("REC" if lab.model == "S31" else "IQ8CHAINLONG") == 1


@pytest.mark.parametrize("fault", ["corrupt", "disconnect", "fsync", "durable_read"])
def test_lost_verification_never_initiates_restore(lab, tmp_path, monkeypatch, fault):
    local = lab.modes.transport
    manifest(lab, tmp_path)
    one = plan(lab, tmp_path, capture=True)
    out = tmp_path / "attempt"
    if fault == "fsync":
        save = wired._private

        def fail(path, data):
            if path.name == "capture.iq8":
                raise OSError("fsync")
            save(path, data)

        monkeypatch.setattr(wired, "_private", fail)
    elif fault == "durable_read":
        old = Path.read_bytes
        monkeypatch.setattr(
            Path,
            "read_bytes",
            lambda path: b"bad" if path.name == "capture.iq8" else old(path),
        )
    else:
        setattr(lab, fault, True)
    report = wired.dual_execute(local, one, lab.device.boot, out)
    assert not report["success"] and not report["restored"] and report["error"]
    assert lab.device.running == "iq" and lab.commands.count("MCOMMIT") == 1
    assert (out / "unverified.partial").read_bytes() == (
        lab.raw[:65536] if fault == "disconnect" else lab.raw
    )
    assert not (out / "before-recovery.json").exists()


def test_existing_output_stale_boot_or_nonidle(lab, tmp_path):
    local = lab.modes.transport
    manifest(lab, tmp_path)
    one = plan(lab, tmp_path)
    with pytest.raises(FileExistsError):
        wired.dual_execute(local, one, lab.device.boot, tmp_path)
    with pytest.raises(PermissionError):
        wired.dual_execute(local, one, "f" * 16, tmp_path / "stale")
    lab.device.idle = False
    with pytest.raises(ModeError):
        wired.dual_preflight(local, one)
    assert set(lab.commands) == {"MINFO"}
    assert not (tmp_path / "stale").exists()


@pytest.mark.parametrize(
    "mutation", ["elf", "sync", "stream", "headers", "offset", "serial", "profile"]
)
def test_mismatch_before_open(lab, tmp_path, mutation):
    path = manifest(lab, tmp_path)
    pair = json.loads(path.read_bytes())
    if mutation == "elf":
        pair["iq"]["elf_sha256"] = "e" * 64
    elif mutation == "sync":
        pair["sync_bench"] = True
    elif mutation == "stream":
        pair["stream_bench"] = True
    elif mutation == "headers":
        pair["csi"]["commands"].append("@IPREP ")
    elif mutation == "offset":
        pair["csi"]["offset"] = dual.SLOTS["iq"]
    elif mutation == "serial":
        lab.modes.transport.boards[lab.mac].bridge = True
    path.write_text(json.dumps(pair))
    with pytest.raises(ValueError):
        if mutation == "profile":
            wired.dual_plan(
                lab.modes.transport, lab.mac, tmp_path, lab.profile["id"], order="QI"
            )
        else:
            plan(lab, tmp_path)
    assert lab.opened == 0


def test_dual_command_requires_consent_and_holds_guard(lab, tmp_path, monkeypatch):
    local = lab.modes.transport
    manifest(lab, tmp_path)
    binding = tmp_path / "bindings.json"
    binding.write_text(
        json.dumps(
            {"schema_version": 1, "devices": [local.boards[lab.mac].model_dump()]}
        )
    )
    monkeypatch.setattr(wired, "LocalModes", lambda boards: local)
    args = [str(binding), "--mac", lab.mac, "--reports", str(tmp_path)]
    wired.dual_cli(args)
    for invalid in (
        ["--preflight"],
        ["--epoch", "fake", "--execute", lab.device.boot],
        ["--epoch", "fake", "--execute", "none", "--out", str(tmp_path)],
    ):
        with pytest.raises(SystemExit):
            wired.dual_cli([*args, *invalid])
    assert lab.opened == 0
    epoch = tmp_path.name
    old = lab.write

    def check_lock(data):
        assert not PortGuard(epoch).acquire(timeout=0)
        return old(data)

    monkeypatch.setattr(lab, "write", check_lock)
    args += ["--epoch", epoch]
    wired.dual_cli([*args, "--preflight"])
    assert lab.commands == ["MINFO"]
    wired.dual_cli(
        [*args, "--execute", lab.device.boot, "--out", str(tmp_path / "round")]
    )
    assert lab.device.running == "csi" and lab.commands.count("MCOMMIT") == 2
    with PortGuard(epoch):
        pass
