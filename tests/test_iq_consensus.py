"""No decoder fallback and no promotion of a diagnostic vote into the audit."""

import json
import re

import pytest
from test_iq_frame_view import _mixed
from test_iq_he import _make

from tools.acceptance import iq_consensus, iq_frame_view, iq_he
from tools.acceptance.iq_marker_diagnostic import segment_levels


def test_levels_at_unshifted_offsets_count_pairs_not_components():
    raw = bytes([64, 0]) * 672 + bytes([128, 127]) + bytes([64, 0]) * 671
    levels = segment_levels(raw, 0, 1344)
    assert levels["clipped"] == [0, 0, 1, 0, 0]
    assert levels["dbfs"][2] > levels["dbfs"][1] == -6.02
    with pytest.raises(ValueError):
        segment_levels(raw, 1, 1344)


def test_multi_window_vote_is_separate_from_accepted_evidence(tmp_path, capsys):
    p = _mixed(tmp_path)
    before = {x: x.read_bytes() for x in tmp_path.rglob("*") if x.is_file()}
    assert iq_consensus.main([str(p), "--dual-ltf"]) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed)
    assert result["diagnostic_only"] and result["candidate_supported"]
    assert result["same_event_verified"] and not result["relative_fit_supported"]
    assert result["original_error"] == "MARKER_AMBIGUOUS_OR_WEAK"
    assert not result["sample_sync_verified"] and not result["absolute_time_verified"]
    assert result["reference_model"] == "S31" and result["peer_model"] == "C5"
    assert result["candidate_offset_us"] == 0.65
    assert result["matches"]["B"]["agreement"] == 4
    assert not result["matches"]["B"]["segments"][2]["accepted"]
    assert result["fit"]["validation_residual_samples"] == 0
    out = tmp_path / "report.html"
    stats = iq_frame_view.render(p, out, consensus=True)
    assert (
        stats["diagnostic_candidate_supported"] and not stats["relative_fit_supported"]
    )
    doc = out.read_text(encoding="utf-8")
    assert json.loads(re.search(r"const data=(.+);", doc)[1])["consensus"] == result
    source = json.loads((p / "result.json").read_bytes())
    for value in [
        *source["before"],
        source["run_id"],
        str(tmp_path.name),
        "mpdu_hex",
        "slice_sha256",
    ]:
        assert value not in printed and value not in doc
    assert before == {
        x: x.read_bytes() for x in tmp_path.rglob("*") if x.is_file() and x != out
    }
    with pytest.raises(SystemExit):
        iq_consensus.main([str(p)])
    assert tmp_path.name not in capsys.readouterr().err
    (p / "decoder-dual-ltf").rename(p / "decoder")
    with pytest.raises(ValueError, match="DETECTOR_MISMATCH"):
        iq_consensus.inspect_round(p)


def test_old_single_target_checked_and_stale_audit_refused(tmp_path):
    p, exchange, _ = _make(tmp_path)
    iq_he.verify(p, exchange)
    exchange.rename(p / "decoder")
    report = iq_consensus.inspect_round(p)
    assert report["relative_fit_supported"] and report["candidate_supported"]
    assert report["reference_model"] == report["peer_model"] == "C5"
    assert set(report["targets"]) == {"D1"}
    path = p / "decoder" / "audit.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="AUDIT_CHANGED"):
        iq_consensus.inspect_round(p)
