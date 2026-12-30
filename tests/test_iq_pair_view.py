"""Offline report checks with private decoder doubles. No radios or live Hub."""

import json
import math
import re

import h5py
import numpy as np
import pytest
from test_iq_events import TAG
from test_iq_he import _json, _make

from tools.acceptance import iq_he, iq_pair_h5, iq_pair_view


def _round(tmp, *, mixed=False, unaligned=False):
    tmp.mkdir()
    directory, exchange, response = _make(tmp, models=("S31", "C5") if mixed else None)
    if unaligned:
        response["receivers"][1]["rows"][1].update(
            stage="non_he", quality=0, last=0, frame=""
        )
    response["decoder"] = "private-decoder-name"
    _json(exchange / "response.json", response)
    exchange.rename(directory / "decoder")
    result = iq_he.verify(directory, directory / "decoder")
    assert result["same_event_verified"]
    assert result["relative_fit_supported"] is not unaligned
    iq_pair_h5.archive(
        directory, directory / "decoder", write=directory.with_suffix(".h5")
    )
    return directory


def test_multiple_local_rounds_preserve_sources_and_expose_only_aggregates(
    tmp_path, capsys
):
    directories = [_round(tmp_path / "a"), _round(tmp_path / "b", mixed=True)]
    sources = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    page = tmp_path / "view.html"
    cmd = [*map(str, directories), "--write", str(page)]
    assert iq_pair_view.main(cmd) == 0
    assert json.loads(capsys.readouterr().out) == {
        "rounds": 2,
        "relative_fit_verified": True,
        "absolute_time_verified": False,
    }
    html = page.read_text(encoding="utf-8")
    records = json.loads(re.search(r"const data=(.+);", html)[1])
    assert [r["models"] for r in records] == [["C5", "C5"], ["S31", "C5"]]
    for path, row in zip(directories, records, strict=True):
        source = iq_he._read(path / "result.json")
        proof = iq_he._read(path / "decoder" / "audit.json")
        assert row["round"] == proof["round_no"]
        assert row["shift"] == 13 and row["common"] == row["n"] - 13
        assert row["interval"] == [0, row["n"] - 13]
        assert [m["id"] for m in row["marks"]] == ["A", "D1", "V", "B"]
        assert len(row["overview"][0]["db"]) == row["n"] // 128
        target = row["marks"][1]
        assert target["pos"] == [40000, 40013]
        assert target["range"] == [-16, 48]
        a, b, corrected = target["lines"]
        assert len(a["db"]) == 160
        # Background noise before the burst is independent on the two receivers.
        assert a["db"][40:] == corrected["db"][40:] != b["db"][40:]
        for sensitive in [
            *source["before"],
            source["run_id"],
            source["round"]["plan_hash"],
            source["round"]["token_sha256"],
            proof["decode_sha256"],
            tmp_path.name,
            TAG.hex(),
            "mpdu",
            "sha256",
            "private-decoder-name",
        ]:
            assert sensitive not in html
    assert "%%%DATA%%%" not in html and "ADC 同步" in html
    assert "default-src 'none'" in html and "https://" not in html
    assert all(p.read_bytes() == existing for p, existing in sources.items())
    with pytest.raises(FileExistsError):
        iq_pair_view.render(directories, page)
    assert page.read_text(encoding="utf-8") == html


def test_non_integer_inverse_mapping_keeps_whole_bins_and_clips_both_edges():
    ref = np.arange(1, 2001, dtype=float) / 3000
    peer = ref[::-1]
    for first, scale, bias, common in (
        (4, 1.00008, -3.2, [4, 2000]),
        (1994, 0.99992, 4.1, [0, 1996]),
        (971, 1.00007, 11.75, [0, 1988]),
    ):
        mark = iq_pair_view._detail([ref, peer], first, common, scale, bias)
        lo, hi = max(common[0], first - 320), min(common[1], first + 960)
        assert mark["range"] == [(lo - first) / 20, (hi - first) / 20]
        start, stop = math.ceil(lo * scale + bias), math.floor(hi * scale + bias)
        corrected = mark["lines"][2]
        assert len(corrected["db"]) == (stop - start) // 8
        assert corrected["step"] == pytest.approx(8 / 20 / scale)
        for i, db in enumerate(corrected["db"]):
            j = start + 8 * i
            assert db == pytest.approx(10 * np.log10(peer[j : j + 8].mean()), abs=0.005)
            x = corrected["start"] + corrected["step"] * i
            assert x == pytest.approx(((j + 4 - bias) / scale - first) / 20)
            assert mark["range"][0] <= x < mark["range"][1]
    with pytest.raises(ValueError, match="MARK_OUTSIDE_INTERSECTION"):
        iq_pair_view._detail([ref, peer], 0, [10, 2000], 1, -10)


def test_component_energy_is_widened_before_squaring():
    power = iq_pair_view._power(bytes((0, 0, 128, 0, 128, 128, 0, 128)))
    np.testing.assert_array_equal(power, [0, 1, 2, 1])
    series = iq_pair_view._line(power, 0, 4, 1, 20)
    assert series["db"] == [-80, 0, 3.01, 0]


def test_excludes_event_only_or_unverified_sources(tmp_path):
    folder = _round(tmp_path / "no-fit", unaligned=True)
    dest = tmp_path / "reject.html"
    with pytest.raises(ValueError, match="RELATIVE_FIT_NOT_VERIFIED"):
        iq_pair_view.render([folder], dest)
    with pytest.raises(ValueError, match="TRUSTED_ROUND_REQUIRED"):
        iq_pair_view.render([folder.with_suffix(".h5")], dest)
    folder.with_suffix(".h5").unlink()
    with pytest.raises(ValueError, match="MATCHING_LOCAL_H5_REQUIRED"):
        iq_pair_view.render([folder], dest)
    assert not dest.exists()


def test_corrupt_or_repeated_round_never_produces_a_partial_report(tmp_path):
    folder = _round(tmp_path / "valid")
    dest = tmp_path / "reject.html"
    with pytest.raises(ValueError, match="DUPLICATE_ROUND"):
        iq_pair_view.render([folder, folder], dest)
    with h5py.File(folder.with_suffix(".h5"), "r+") as file:
        package = next(iter(file["packages"].values()))
        item = next(iter(package["items"].values()))
        group = next(iter(item["rounds"].values()))
        group["segments/1/raw"][0, 0] ^= 1
    with pytest.raises(ValueError):
        iq_pair_view.render([folder], dest)
    assert not dest.exists()


def test_decoder_audit_is_not_trusted_as_a_summary(tmp_path):
    folder = _round(tmp_path / "changed")
    path = folder / "decoder" / "audit.json"
    altered = iq_he._read(path)
    altered["alignment"]["fit"]["offset_samples"] += 2
    _json(path, altered)
    dest = tmp_path / "reject.html"
    with pytest.raises(ValueError, match="AUDIT_CHANGED"):
        iq_pair_view.render([folder], dest)
    assert not dest.exists()
