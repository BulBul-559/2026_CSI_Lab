"""Private CH11 bridge/receiver pairing, without IDF, secrets or serial devices."""

import hashlib
import json
import sys

import pytest
from test_iq_anchor_cli import Wire
from test_iq_dual_build import _image
from test_iq_retained_build import FIRST, RETAINED, _binary, _reports

from tools.acceptance import iq_air_read, iq_anchor, iq_install
from tools.acceptance import iq_build_air_window as window
from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_build_retained_radio import MARKERS

GROUP = "0123456789abcdef" * 2


def images(role, *, full=False):
    markers = list(MARKERS[role])
    markers[0] += "/" + GROUP
    if full:
        capability, *commands = window.MARKERS[role]
        markers.extend([capability + "/" + GROUP, *commands])
    if role == "iq":
        return _binary(*FIRST, *RETAINED, "ERR IHGET", *markers)
    base = (
        _image("c5", "csi", mode=True)[:-32]
        + b"\0"
        + b"\0".join(m.encode() for m in markers)
    )
    return base + hashlib.sha256(base).digest()


def app(role, *, full=False):
    return dual.check_image(
        images(role, full=full),
        "c5",
        role,
        sync_bench=role == "iq",
        mode_bench=role == "csi",
        radio_group=GROUP,
        air_window=full,
    )


def pairs(*, full=False):
    csi, iq = _reports()
    iq.update(image=app("iq"), radio_group=GROUP, radio_sources={"lm_read.c": "staged"})
    source = {"mode_bench.c": "c", "mode_bench.h": "h"}
    base = {
        k: csi[k]
        for k in (
            "idf_commit",
            "target",
            "bootloader",
            "mode_sources",
            "partition_sha256",
        )
    }
    base.update(mode_group=GROUP, maintenance_sources=source)
    bridge = dict(
        base,
        app="csi",
        image=app("csi"),
        radio_group=GROUP,
        radio_sources={"lm_read.c": "copy"},
    )
    other = dict(
        base,
        app="iq",
        image=dual.check_image(
            _image("c5", "iq", mode=True), "c5", "iq", mode_bench=True
        ),
    )
    if full:
        for report in (iq, bridge):
            report.update(
                image=app(report["app"], full=True),
                window_sources={"iq_air_window.h": "staged"},
            )
    return (csi, iq), (bridge, other)


@pytest.mark.parametrize("full", [True, False])
def test_special_images_are_bound_to_their_usb_role(full):
    for expected, inputs in zip((1, 0), pairs(full=full), strict=True):
        report = dual.check_pair(*inputs)
        assert report.get("air_window", False) is full
        for firmware_id in range(3):
            board = {"firmware_id": firmware_id}
            if firmware_id == expected:
                iq_install.check_radio_role(board, report)
            else:
                with pytest.raises(ValueError):
                    iq_install.check_radio_role(board, report)


@pytest.mark.parametrize("role", ["csi", "iq"])
def test_radio_cannot_be_marked_wired_or_move_between_groups(role):
    assert set(app(role)["commands"]) >= set(MARKERS[role])
    image = images(role)
    for group in [None, "0" * 32, "0", "z" * 32]:
        with pytest.raises(ValueError):
            dual.check_image(
                image,
                "c5",
                role,
                sync_bench=role == "iq",
                mode_bench=role == "csi",
                radio_group=group,
            )
    with pytest.raises(ValueError):
        dual.check_image(image, "c5", role, radio_group=GROUP)


def test_pairs_are_not_interchangeable():
    (csi, iq), (bridge, other) = pairs()
    assert dual.check_pair(csi, iq)["radio_app"] == "iq"
    assert dual.check_pair(bridge, other)["radio_app"] == "csi"
    assert (
        dual.report_directory(
            True, False, retained=True, readback=True, radio_app="iq"
        ).name
        == "iq-dual-air-read"
    )
    assert (
        dual.report_directory(False, False, mode_bench=True, radio_app="csi").name
        == "iq-dual-air-bridge"
    )
    for left, right in (
        (bridge, iq),
        (csi, other),
        (csi, dict(iq, radio_group=None)),
        (bridge, dict(other, mode_group="0" * 32)),
        (dict(bridge, radio_sources={}), other),
        (csi, dict(iq, image=dict(iq["image"], commands=FIRST + RETAINED))),
    ):
        with pytest.raises(ValueError):
            dual.check_pair(left, right)


@pytest.mark.parametrize(
    "args",
    [
        [
            "--target",
            "c5",
            "--app",
            "iq",
            "--sync-bench",
            "--iram-drain",
            "--first-plan",
        ],
        ["--target", "s31", "--app", "csi", "--mode-bench"],
        ["--target", "c5", "--mode-bench"],
        ["--target", "c5", "--app", "iq", "--mode-bench"],
        ["--inspect", "tmp/unused"],
    ],
)
def test_no_radio_on_other_profiles(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["cmd", "--retained-radio", *args])
    monkeypatch.setattr(
        dual, "build", lambda *_a, **_kw: pytest.fail("IDF not expected")
    )
    with pytest.raises(SystemExit) as exc:
        dual.main()
    assert exc.value.code == 2


def session(tmp_path, monkeypatch, fault, *, full=False):
    local = Wire()
    relay, leaf, sender = local.boards
    monkeypatch.setattr(
        iq_air_read, "SERIALS", {m: i for i, m in enumerate(local.boards)}
    )
    for mac, board in local.boards.items():
        board.serial = mac
    local.boards[sender].model = "S31"
    local.boards[relay].bridge = True
    leaf_report, bridge_report = (dual.check_pair(*pair) for pair in pairs(full=full))
    for mac, report in ((leaf, leaf_report), (relay, bridge_report)):
        for key in ("iq", "csi"):
            report[key]["elf_sha256"] = getattr(local.boards[mac], key + "_elf")
    plan = {
        "tx": sender,
        "rx": [leaf],
        "retained_bench": True,
        "no_announce": True,
        "first_anomaly": True,
        "trace_tail": leaf_report["anchor_tail"],
    }
    if fault == "other_group":
        bridge_report.update(radio_group="9" * 32, mode_group="9" * 32)
    if fault == "serial":
        local.boards[relay].serial = leaf
    if fault == "same":
        plan["tx"] = relay
    if fault == "wrong":
        bridge_report["csi"]["elf_sha256"] = "a" * 64
    if fault == "not_bridge":
        local.boards[relay].bridge = False
    if fault == "published":
        plan["published"] = {}
    if fault == "missing":
        leaf_report["iq"]["commands"] = list(RETAINED)
    if fault == "mixed":
        bridge_report.pop("air_window")
    path = tmp_path / "bridge.json"
    path.write_text(json.dumps(bridge_report))
    (tmp_path / "c5-pair.json").write_text(json.dumps(leaf_report))
    return (
        local,
        plan,
        iq_air_read.configuration(
            local, plan, tmp_path, relay, path, full=full ^ (fault == "flip")
        ),
    )


def test_window_capability_must_match_both_ends_and_explicit_flag(
    tmp_path, monkeypatch
):
    _, _, config = session(tmp_path, monkeypatch, None, full=True)
    assert config["scope"] == iq_air_read.WINDOW_SCOPE
    assert config["ttl_ms"] == 30000
    for full, fault in [(False, "flip"), (True, "flip"), (True, "mixed")]:
        with pytest.raises(ValueError):
            session(tmp_path, monkeypatch, fault, full=full)


@pytest.mark.parametrize(
    "fault",
    ["other_group", "serial", "same", "wrong", "not_bridge", "published", "missing"],
)
def test_refuse_wrong_manifest_before_touching_port(tmp_path, monkeypatch, fault):
    with pytest.raises(ValueError):
        session(tmp_path, monkeypatch, fault)


def test_probe_preflight_cannot_reuse_a_wired_ticket(tmp_path, monkeypatch):
    local, plan, config = session(tmp_path, monkeypatch, None)
    plain = iq_anchor.preflight(local, plan)
    probe = iq_anchor.preflight(local, plan, air=config)
    assert probe["air_probe"]["via"] == config["via"]
    assert not local.history
    for old, new in [(plain, config), (probe, None)]:
        with pytest.raises(PermissionError):
            iq_anchor.execute(
                local,
                plan,
                iq_anchor.scoped_ticket("test", old),
                tmp_path / "out",
                air=new,
                epoch="test",
                release_saved=True,
            )
    assert not (tmp_path / "out").exists()
    assert not local.history
