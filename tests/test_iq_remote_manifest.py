"""The CH11 passive leaf is never a wired trigger, a stock reader or a mode-only app."""

import hashlib
from copy import deepcopy

import pytest
from test_iq_dual_build import _image

from tools.acceptance import iq_dual_build as dual
from tools.acceptance import iq_remote_manifest as remote

GROUP = "a1" * 16


def image(app, *, extra=b"", skip=""):
    content = _image("c5", app)[:208]
    for marker in remote._markers(app):
        if marker == skip:
            continue
        if marker.startswith(("CSI-LAB/REMOTE/", "CSI-LAB/IW/")):
            marker += "/" + GROUP
        content += marker.encode() + b"\0"
    content += extra
    return content + hashlib.sha256(content).digest()


def inspect(app, data, group=GROUP):
    return dual.check_image(
        data,
        "c5",
        app,
        sync_bench=app == "iq",
        mode_bench=True,
        radio_group=group,
        air_window=True,
        remote_snapshot=True,
    )


def reports(active):
    base = {
        "target": "c5",
        "bootloader": {},
        "partition_sha256": dual.TABLE_SHA256,
        "idf_commit": dual.iq_build.IDF,
        "mode_sources": {"lab_mode.c": "a"},
        "maintenance_sources": {"mode_bench.c": "b", "mode_bench.h": "c"},
        "mode_group": GROUP,
    }
    records = {}
    for app in ("csi", "iq"):
        part = records[app] = dict(deepcopy(base), app=app)
        if app != active:
            part.update(
                image=dual.check_image(
                    _image("c5", app, mode=True), "c5", app, mode_bench=True
                )
            )
            continue
        part.update(
            image=inspect(app, image(app)),
            radio_group=GROUP,
            remote_snapshot=True,
            window_sources={"iq_air_window.h": "d"},
            remote_sources={"iq_remote.h": "e"},
            radio_sources={"lm_read.c": "g"},
        )
        if app == "iq":
            part.update(
                iram_drain=True,
                priority_plan=True,
                trace_plan=True,
                retained_bench=True,
                anchor_tail=list(dual.PRIORITY_TAIL),
                anchor_ninth_pairs=8640,
                bench_sources={
                    "iq_rx_bench.h": "x",
                    "iq_tx_wire.h": "y",
                    "iq_retained.h": "z",
                },
            )
    return records


@pytest.mark.parametrize("role", ["csi", "iq"])
def test_staging_and_install_discriminate_capabilities(role):
    pair = dual.check_pair(**reports(role))
    assert pair["radio_app"] == role and pair["remote_snapshot"] is True
    assert pair["mode_group"] == pair["radio_group"] == GROUP
    assert pair["mode_bench"] is True and pair["air_window"] is True
    assert ("retained_bench" in pair) == (role == "iq")
    assert "sync_bench" not in pair
    dest = dual.report_directory(
        False, False, radio_app=role, air_window=True, remote_snapshot=True
    )
    assert dest.name == "iq-dual-remote-" + ("bridge" if role == "csi" else "leaf")
    assert dest != dual.report_directory(False, False, radio_app=role, air_window=True)


@pytest.mark.parametrize("role", ["csi", "iq"])
def test_reject_mislabelled_radio_before_opening_any_port(role):
    with pytest.raises(ValueError):
        dual.check_image(image(role), "c5", role, mode_bench=True)
    for raw in (
        image(role, skip="IHWINDOW "),
        image(role, extra=b"IARMED "),
        image(role, extra=b"@IHLINK "),
        image(role, extra=b"IHPART "),
    ):
        with pytest.raises(ValueError):
            inspect(role, raw)
    with pytest.raises(ValueError):
        inspect(role, image(role), "ff" * 16)
    with pytest.raises(ValueError):
        dual.stage(None, "c5", role, remote_snapshot=True)


@pytest.mark.parametrize("role", ["csi", "iq"])
@pytest.mark.parametrize(
    "fault",
    [
        "partner",
        "both",
        "identity",
        "wrong_group",
        "source",
        "markers",
        "alias",
        "pretend",
        "no_reader",
    ],
)
def test_wrong_remote_pair_is_never_installable(role, fault):
    pair = reports(role)
    app = pair[role]
    other = "iq" if role == "csi" else "csi"
    if fault == "partner":
        pair[other]["image"]["commands"] = dual.COMMANDS
    if fault == "both":
        pair[other] = reports(other)[other]
    if fault == "identity":
        pair[other]["image"]["elf_sha256"] = app["image"]["elf_sha256"]
    if fault == "wrong_group":
        pair[other]["mode_group"] = "ff" * 16
    if fault == "source":
        del app["remote_sources"]
    if fault == "markers":
        app["image"]["commands"] += ("IARMED ",)
    if fault == "alias":
        app["remote_snapshot"] = 1
    if fault == "pretend":
        app.pop("remote_snapshot")
        app.pop("remote_sources")
    if fault == "no_reader":
        app["image"]["commands"] = tuple(
            c for c in app["image"]["commands"] if c != "IHWINDOW "
        )
    with pytest.raises(ValueError):
        dual.check_pair(**pair)
