"""Offline retained C5 image, pair and output isolation. Never invoke IDF."""

import hashlib
import json
import struct
import sys

import pytest
from test_iq_dual_build import _config, _image, _table
from test_iq_mixed_anchor import config

from tools.acceptance import iq_anchor as cli
from tools.acceptance import iq_build_retained as hold
from tools.acceptance import iq_dual_build as dual
from tools.acceptance.iq_build_bench import NO_ANNOUNCE, PRIORITY_MARKER, PRIORITY_TAIL

FIRST = ("@IFIRST 1 ", "@ITRACE 1 ", PRIORITY_MARKER)
RETAINED = ("@IHOLD 1 ", "@IHCHECK 1 ", "@IHFREE 1 ")


def _binary(*markers, app="iq", target="c5", sync=True):
    body = _image(target, app, bench=sync)[:-32]
    for marker in markers:
        body += b"\0" + marker.encode("ascii")
    if PRIORITY_MARKER in markers:
        body += b"\0ERR ITRACE EMPTY\0ERR IFIRST EMPTY\0"
        body += struct.pack("<16I", *PRIORITY_TAIL)
    return body + hashlib.sha256(body).digest()


@pytest.mark.parametrize("omitted", (*FIRST, *RETAINED))
def test_retention_requires_every_command_and_all_first_diagnostics(omitted):
    markers = tuple(s for s in FIRST + RETAINED if s != omitted)
    with pytest.raises(ValueError):
        dual.check_image(_binary(*markers), "c5", "iq", sync_bench=True)


@pytest.mark.parametrize("marker", RETAINED)
def test_no_retention_marker_in_plain_iq_csi_or_other_chip_images(marker):
    for target in ("c5", "s31"):
        for app in ("iq", "csi"):
            with pytest.raises(ValueError):
                dual.check_image(
                    _binary(marker, target=target, app=app, sync=False), target, app
                )
    for target, app in (("c5", "iq"), ("c5", "csi"), ("s31", "csi")):
        with pytest.raises(ValueError):
            dual.check_image(
                _binary(marker, target=target, app=app), target, app, sync_bench=True
            )


def _reports():
    common = {
        "target": "c5",
        "idf_commit": dual.iq_build.IDF,
        "mode_sources": {"lab_mode.c": "a", "lab_mode.h": "b"},
        "partition_sha256": dual.TABLE_SHA256,
        "bootloader": dual.check_image(_image("c5"), "c5"),
    }
    tx = _binary(NO_ANNOUNCE, "@IREADY ", "@IPREPC ", "@ILAT ", app="csi")
    csi = dict(
        common,
        app="csi",
        bench_sources={"iq_tx_wire.h": "wire", "iq_tx.c": "tx", "iq_tx.h": "txh"},
        image=dual.check_image(tx, "c5", "csi", sync_bench=True),
    )
    iq = dict(
        common,
        app="iq",
        bench_sources={
            "iq_tx_wire.h": "wire",
            "iq_retained.h": "hold",
            "iq_rx_bench.h": "rx",
        },
        anchor_tail=list(PRIORITY_TAIL),
        anchor_ninth_pairs=8640,
        iram_drain=True,
        trace_plan=True,
        priority_plan=True,
        retained_bench=True,
        image=dual.check_image(_binary(*FIRST, *RETAINED), "c5", "iq", sync_bench=True),
    )
    return csi, iq


def test_quiet_first_and_retained_are_distinct_pair_capabilities():
    assert hold.MARKERS == RETAINED
    csi, iq = _reports()
    retained = dual.check_pair(csi, iq)
    assert retained["hardware_tested"] is False
    assert retained["retained_bench"] is retained["sync_bench"] is True
    assert set(FIRST + RETAINED) <= set(retained["iq"]["commands"])
    with pytest.raises(ValueError):
        dual.check_image(_binary(*FIRST, *RETAINED), "c5", "iq")
    # A legacy quiet pair remains inspectable. Neither side may claim the
    # capability from a stale source file, image command list or report bit.
    plain = dual.check_image(_binary(*FIRST), "c5", "iq", sync_bench=True)
    with pytest.raises(ValueError):
        dual.check_pair(csi, dict(iq, image=plain))
    iq.pop("retained_bench")
    with pytest.raises(ValueError):
        dual.check_pair(csi, iq)
    iq["image"] = plain
    with pytest.raises(ValueError):
        dual.check_pair(csi, iq)
    iq["bench_sources"].pop("iq_retained.h")
    assert "retained_bench" not in dual.check_pair(csi, iq)


@pytest.mark.parametrize("omitted", (*RETAINED, *FIRST, NO_ANNOUNCE))
def test_retained_pair_cannot_lose_a_marker_after_inspection(omitted):
    csi, iq = _reports()
    image = (csi if omitted == NO_ANNOUNCE else iq)["image"]
    image["commands"] = [s for s in image["commands"] if s != omitted]
    with pytest.raises(ValueError):
        dual.check_pair(csi, iq)


@pytest.mark.parametrize(
    "change",
    [
        {"retained_bench": 1},
        {"trace_plan": False},
        {"iram_drain": False},
        {"priority_plan": False},
        {"anchor_ninth_pairs": 8320},
        {"anchor_tail": dual.FIRST_PRIORITY_TAIL},
        {"anchor_tail": list(PRIORITY_TAIL[:-1]) + [0]},
        {"anchor_pairs": dual.SHORT_PAIRS},
    ],
)
def test_forged_retained_pair_metadata_rejected(change):
    csi, iq = _reports()
    with pytest.raises(ValueError):
        dual.check_pair(csi, {**iq, **change})


def test_retained_pair_needs_matching_wire_sources():
    csi, iq = _reports()
    csi["bench_sources"].pop("iq_tx_wire.h")
    with pytest.raises(ValueError):
        dual.check_pair(csi, iq)
    iq["bench_sources"].pop("iq_tx_wire.h")
    with pytest.raises(ValueError):
        dual.check_pair(csi, iq)


def test_mixed_client_must_explicitly_choose_retention_before_any_uart(tmp_path):
    wire, tx, a, b = config(tmp_path)
    params = (wire, tx, [a, b], tmp_path, [2000])
    for target in ("s31", "c5"):
        path = tmp_path / f"{target}-pair.json"
        pair = json.loads(path.read_bytes())
        pair["csi"]["commands"].append(NO_ANNOUNCE)
        if target == "c5":
            pair["iram_drain"] = True
            pair["iq"]["commands"].extend(FIRST)
        path.write_text(json.dumps(pair))
    original = cli.layout(*params)
    assert "retained_bench" not in original
    pair["iq"]["commands"].extend(RETAINED)
    path.write_text(json.dumps(pair))
    with pytest.raises(ValueError):
        cli.layout(*params)
    pair["retained_bench"] = True
    path.write_text(json.dumps(pair))
    plan = cli.layout(*params)
    assert plan["retained_bench"] is True
    assert cli.fingerprint(plan) != cli.fingerprint(original)
    for marker in RETAINED:
        changed = json.loads(json.dumps(pair))
        changed["iq"]["commands"].remove(marker)
        path.write_text(json.dumps(changed))
        with pytest.raises(ValueError):
            cli.layout(*params)
    dest = tmp_path / "no-run"
    with pytest.raises(PermissionError, match="release-saved"):
        cli.execute(wire, plan, "no-ticket", dest)
    with pytest.raises(PermissionError, match="release-saved"):
        cli.execute(wire, original, "no-ticket", dest, release_saved=True)
    assert not dest.exists() and not wire.history and not wire.messages


def test_retained_inspection_never_overwrites_first_or_quiet(tmp_path, monkeypatch):
    csi, iq = _reports()
    monkeypatch.setattr(dual, "OUT", tmp_path / "iq-dual")
    retained = tmp_path / "iq-dual-bench-retained"
    assert dual.report_directory(True, False, tail_plan="retained") == retained
    for first, quiet in ((True, True), (False, True), (True, False)):
        other = dual.report_directory(
            True, False, first=first, quiet=quiet, pair_target="c5"
        )
        assert other != retained
        other.mkdir(exist_ok=True)
        (other / "c5-pair.json").write_text("previous")
    monkeypatch.setattr(dual, "report", lambda path: {"rx": iq, "tx": csi}[path.name])
    monkeypatch.setattr(sys, "argv", ["iq_dual_build", "--inspect", "rx", "tx"])
    dual.main()
    pair = json.loads((retained / "c5-pair.json").read_bytes())
    assert pair["retained_bench"] is True
    others = [p for p in tmp_path.glob("*/c5-pair.json") if p.parent != retained]
    assert len(others) == 3 and all(p.read_text() == "previous" for p in others)


def test_cli_opt_in_requires_dedicated_c5_iram_sync(monkeypatch):
    def build(target, app, **options):
        assert (target, app) == ("c5", "iq")
        assert options["sync_bench"] and options["iram_drain"]
        assert options["tail_plan"] == "retained"
        return "mock"

    monkeypatch.setattr(dual, "build", build)
    monkeypatch.setattr(dual, "report", lambda run: _reports()[1])
    base = ["iq_dual_build", "--retained-plan", "--target", "c5", "--app", "iq"]
    args = base + ["--sync-bench", "--iram-drain"]
    for invalid in (
        base,
        base + ["--sync-bench"],
        base + ["--iram-drain"],
        args + ["--first-plan"],
        args + ["--inspect", "old"],
        args + ["--app", "csi"],
        args + ["--target", "s31"],
    ):
        monkeypatch.setattr(sys, "argv", invalid)
        with pytest.raises(SystemExit) as exc:
            dual.main()
        assert exc.value.code == 2
    monkeypatch.setattr(sys, "argv", args)
    dual.main()


def test_staged_retention_header_must_match_linked_image(tmp_path, monkeypatch):
    # If the locally sealed snapshot is present, stage only the IQ overlay
    # in tmp_path. All ELF, application, config and partition bytes are fake.
    if not (dual.iq_build.OUT / "sources.zip").is_file():
        pytest.skip("Requires locally sealed source bundle")
    monkeypatch.setattr(dual, "OUT", tmp_path / "iq-dual")
    monkeypatch.setattr(dual, "TMP", tmp_path.resolve())
    monkeypatch.setattr(dual.iq_build, "check_idf", lambda _: None)
    run = tmp_path / "iq-dual-test"
    src, flags = dual.stage(
        run, "c5", "iq", sync_bench=True, iram_drain=True, tail_plan="retained"
    )
    assert hold.FLAG in flags and "-DLAB_IQ_SYNC_BENCH=ON" in flags
    header = src / "main/iq_retained.h"
    original = header.read_bytes()
    assert original == (dual.MODE / header.name).read_bytes()
    b = run / "b"
    for folder in (b, b / "bootloader"):
        (folder / "config").mkdir(parents=True)
        (folder / "config/sdkconfig.json").write_text(json.dumps(_config("c5")))
    (b / "bootloader/bootloader.bin").write_bytes(_image("c5"))
    (b / "partition_table").mkdir()
    (b / "partition_table/partition-table.bin").write_bytes(_table())
    name = dual.iq_build.TARGETS["c5"][1]
    (b / "project_description.json").write_text(
        json.dumps(
            {
                "target": "esp32c5",
                "project_name": name,
                "app_bin": name + ".bin",
                "project_path": str(src),
                "idf_path": "mock",
            }
        )
    )
    (b / (name + ".elf")).write_bytes(b"iq")
    image = b / (name + ".bin")
    image.write_bytes(_binary(*FIRST))
    with pytest.raises(ValueError, match="Retention source and image"):
        dual.report(run)
    image.write_bytes(_binary(*FIRST, *RETAINED))
    with pytest.raises(ValueError, match="reader and image"):
        dual.report(run)
    image.write_bytes(_binary(*FIRST, *RETAINED, "ERR IHGET"))
    result = dual.report(run)
    assert result["bench_sources"][header.name] == hashlib.sha256(original).hexdigest()
    assert result["retained_bench"] is True
    out = tmp_path / "iq-dual-bench-retained-read"
    assert len(list(out.glob("c5-iq-*.json"))) == 1
    header.rename(header.with_suffix(".absent"))
    with pytest.raises(ValueError, match="Retention source and image"):
        dual.report(run)
