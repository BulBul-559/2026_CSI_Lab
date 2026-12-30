"""Pair only the isolated passive C5 leaf and its dedicated bridge with stock
LM1 maintenance partners. Never advertise the trigger or wired capture bench.
"""

import re

from . import iq_build_air_window as window
from . import iq_build_mode as modes
from . import iq_dual_build as dual


def _group(group):
    if not isinstance(group, str) or not re.fullmatch("[a-f0-9]{32}", group):
        raise ValueError("Invalid remote group")
    return group


def _markers(app):
    from . import iq_build_remote as remote

    if app == "iq":
        required = (*dual.RETAINED_MARKERS, "ERR IHGET", "@ITRACE 1 ", "@IFIRST 1 ")
    else:
        required = ("@LAB ", *modes.MARKERS["csi"])
    return (*dual.COMMANDS, *required, *window.MARKERS[app], *remote.MARKERS[app])


def image_markers(app, group, image):
    from . import iq_build_remote as remote

    _group(group)
    if app not in ("iq", "csi"):
        raise ValueError("Expected remote bridge or leaf")
    for family in (window, remote):
        tag = f"{family.MARKERS[app][0]}/{group}".encode()
        other = family.MARKERS["iq" if app == "csi" else "csi"][0]
        if tag not in image or other.encode() in image:
            raise ValueError("Wrong remote role or authority")
    required = _markers(app)
    # IQ is armed only by the dedicated authenticated one-shot request.
    forbidden = (
        b"IARMED ",
        b"@ANCHOR ",
        b"IQ8CHAINLONG ",
        b"FREQ 2462",
        b"@IPREP ",
        b"@ISTAT ",
        b"@ESR2 1",
        b"@IHLINK ",
        b"IHPART ",
        b"CSI-LAB/IH/",
    )
    if any(s in image for s in forbidden):
        raise ValueError("Unexpected RF, capture or read-only bench dispatcher")
    # The bridge's "@IHWINDOW 1 " reply alone cannot prove request handling.
    # Check the command terminator, allowing compiler string suffix pooling.
    missing = [
        s
        for s in required
        if s.encode() + (b"\0" if s == "IHWINDOW " else b"") not in image
    ]
    if missing:
        raise ValueError(f"Remote {app} markers missing: {missing}")
    return required


def check_pair(csi, iq):
    """Verify role and common configuration again before any installation."""
    apps = (csi, iq)
    members = [r for r in apps if r.get("remote_snapshot") is True]
    if len(members) != 1:
        raise ValueError("Pair one remote application with one maintenance application")
    active = members[0]
    bridge = active is csi
    partner = iq if bridge else csi
    group = _group(active.get("radio_group"))
    if any(
        k in partner
        for k in (
            "remote_sources",
            "remote_snapshot",
            "radio_group",
            "radio_sources",
            "window_sources",
            "bench_sources",
            "retained_bench",
        )
    ):
        raise ValueError("Remote companion must be the original maintenance image")
    for app, record in zip(("csi", "iq"), apps, strict=True):
        image = record["image"]
        required = (
            _markers(app)
            if record is active
            else (
                *dual.COMMANDS,
                *(("@LAB ",) if app == "csi" else ()),
                *modes.MARKERS[app],
            )
        )
        if (
            record["app"] != app
            or record["target"] != "c5"
            or record.get("mode_group") != group
            or set(record.get("maintenance_sources", {})) != set(modes.MODULES)
            or record.get("partition_sha256") != dual.TABLE_SHA256
            or image["offset"] != dual.SLOTS[app]
            or set(image["commands"]) != set(required)
            or any(
                field in record
                for field in (
                    "s31_rx_bench",
                    "blocks_sources",
                    "stream_sources",
                    "split_sixth",
                    "anchor_pairs",
                )
            )
        ):
            raise ValueError("Incompatible remote dual-slot manifest")
    if (
        any(
            csi[k] != iq[k]
            for k in ("mode_sources", "maintenance_sources", "idf_commit")
        )
        or csi["image"]["elf_sha256"] == iq["image"]["elf_sha256"]
        or not all(
            active.get(k) for k in ("radio_sources", "window_sources", "remote_sources")
        )
        or "bench_sources" in csi
        or ("retained_bench" in csi)
    ):
        raise ValueError("Mismatched remote build sources")
    if not bridge and (
        not all(
            iq.get(k) is True
            for k in ("iram_drain", "priority_plan", "trace_plan", "retained_bench")
        )
        or iq.get("anchor_ninth_pairs") != 8640
        or tuple(iq.get("anchor_tail", ())) != dual.PRIORITY_TAIL
        or set(iq.get("bench_sources", {}))
        != {"iq_tx_wire.h", "iq_rx_bench.h", "iq_retained.h"}
    ):
        raise ValueError("Expected full frozen C5 receiver")
    return {
        "target": "c5",
        "partition_sha256": dual.TABLE_SHA256,
        "bootloader": csi["bootloader"],
        "hardware_tested": False,
        "remote_snapshot": True,
        "air_window": True,
        "mode_bench": True,
        "mode_group": group,
        "radio_group": group,
        "radio_app": active["app"],
        **(
            {}
            if bridge
            else {
                "retained_bench": True,
                "iram_drain": True,
                "trace_plan": True,
                "priority_plan": True,
                "anchor_ninth_pairs": 8640,
                "anchor_tail": list(dual.PRIORITY_TAIL),
            }
        ),
        "csi": csi["image"],
        "iq": iq["image"],
    }
