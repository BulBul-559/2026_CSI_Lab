"""Synthetic, stopped TestClient stores, generated preambles, no MATLAB or RF."""

import json
import shutil
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest
import test_iq_anchor_archive as bench
from test_hub import auth, client
from test_iq_decoded_archive import Frames
from test_iq_events import TAG, packet

from csi_lab.app import create_app
from csi_lab.http import Problem
from csi_lab.store import Store, encode, uid
from tools.acceptance import iq_hub_partial as tool


class Interrupted(Frames):
    queued = 2
    reason = "TIMEOUT"

    def execute(self, doc, pre, *, save, **kwargs):
        failed = {}

        def cut(report, payloads):
            shot = report["round"]
            n, events = shot["round_no"], shot["times"]
            prefix = []
            for i, t in enumerate(events[: self.queued]):
                cb = (
                    t["callback_us"] if i < self.queued - 1 else t["scheduled_us"] + 855
                )
                prefix.append(
                    f"@ITIME {n} {i} {t['kind']} {t['slot']} {i} {t['scheduled_us']} {t['submitted_us']} {cb} 1"
                )
            lat = shot["tx_latency"]
            lat[self.queued - 1] = lat[self.queued - 1].rsplit(" ", 1)[0] + f" {cb}"
            for i in range(self.queued, len(events)):
                lat[i] = f"@ILAT {n} {i} -1 -1 -1"
            shot.update(
                trigger_verified=False,
                times=[],
                failed_times=prefix,
                tx_status=f"@ISTAT {n} failed {self.queued} {self.queued} {len(events)} {self.reason} home",
            )
            for receiver in self.receipt["receivers"]:
                for row in receiver["rows"][self.queued - 1 :]:
                    row.update(stage="format", frame="", quality=0, last=0)
            failed.update(shot)
            save(report, payloads)

        report = super().execute(doc, pre, save=cut, **kwargs)
        report["round"] = failed
        return report


def _trial(tmp_path, monkeypatch, *, dual=False, queued=2, reason="TIMEOUT"):
    monkeypatch.setattr(bench, "MockAnchor", Interrupted)
    monkeypatch.setattr(Interrupted, "queued", queued)
    monkeypatch.setattr(Interrupted, "reason", reason)
    src = tmp_path / "origin"
    with client(create_app(src / "store", "first")) as hub:
        auth(hub)
        _, row, mock = bench.run(hub, dual=dual)
        assert (
            row["state"] == "incomplete"
            and row["error"] == "IQ_ANCHOR_TRIGGER_UNVERIFIED"
        )
    (src / "run-private.json").write_text(encode(row), "utf8")
    copy = shutil.copytree(src, tmp_path / "copy")
    return copy, row["run_id"], tmp_path / "private", mock.receipt


def _record(tree):
    return {p.relative_to(tree): p.read_bytes() for p in tree.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "dual,queued,reason,expected,not_queued",
    [
        (False, 2, "TIMEOUT", ["A"], ["D1", "V", "B"]),
        (False, 2, "LATE_ACK", ["A"], ["D1", "V", "B"]),
        (False, 3, "TIMEOUT", ["A", "D1"], ["V", "B"]),
        (True, 5, "LATE_ACK", ["A", "D1", "V", "D2"], ["B"]),
    ],
)
def test_real_hub_format_keeps_failure_separate(
    tmp_path, monkeypatch, capsys, dual, queued, reason, expected, not_queued
):
    src, key, x, reply = _trial(
        tmp_path, monkeypatch, dual=dual, queued=queued, reason=reason
    )
    before = _record(src)
    opts = [str(src), "--run-id", key]
    assert tool.main([*opts, "--prepare", str(x)]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts["candidate_counts"] == ([5, 5] if dual else [4, 4])
    request = json.loads((x / "request.json").read_bytes())
    assert request["detector"] == "dual_ltf" and TAG.hex() not in encode(request)
    for item in request["receivers"]:
        assert item["path"] == str((x / (item["mac"] + ".iq8")).resolve())
    (x / "response.json").write_text(encode(reply), "utf8")
    assert tool.main([*opts, "--inspect", str(x)]) == 0
    text = capsys.readouterr().out
    result = json.loads(text)
    assert (
        result["failure_reason"] == reason and result["failure_stage"] == expected[-1]
    )
    assert result["not_queued"] == not_queued
    assert result["scope"] == "failed-round-diagnostic-only"
    for i, lane in enumerate(result["receivers"]):
        assert lane["order"] == ("IQ", "QI")[i]
        assert lane["model"] == ("C5" if dual or i == 0 else "S31")
        assert not lane["missing"] and [f["label"] for f in lane["frames"]] == expected
        assert lane["frames"][0]["nominal_us"] == 1000
        assert lane["frames"][0]["delta_us"] == 13 * i / 20
    for word in (
        TAG.hex(),
        key,
        request["run_id"],
        request["tx"],
        tmp_path.name,
        "same_event_verified",
        "aligned",
        "mpdu",
        *[r["mac"] for r in request["receivers"]],
    ):
        assert word not in text
    assert _record(src) == before
    assert {p.suffix for p in x.iterdir()} == {".json", ".iq8"} and len(
        list(x.iterdir())
    ) == 4


def test_requires_stopped_bound_copy_and_separate_exchange(tmp_path, monkeypatch):
    src, key, x, _ = _trial(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="SEPARATE"):
        tool.prepare(src, key, src / "exchange")
    with pytest.raises(ValueError, match="RUN_MISMATCH"):
        tool.prepare(src, uid(), x)
    store = Store(src / "store")
    store.acquire()
    try:
        with pytest.raises(ValueError, match="STOPPED"):
            tool.prepare(src, key, x)
    finally:
        store.close()
    wal = src / "store" / "lab.sqlite-wal"
    wal.write_bytes(b"x")
    with pytest.raises(ValueError, match="CHECKPOINT"):
        tool.prepare(src, key, x)
    wal.unlink()
    private = src / "run-private.json"
    old = private.read_bytes()
    obj = json.loads(old)
    obj["segments"].reverse()
    private.write_text(encode(obj), "utf8")
    with pytest.raises(ValueError, match="RECORD_CHANGED"):
        tool.prepare(src, key, x)
    private.write_bytes(old)
    next((src / "store" / "objects").glob("*/*")).write_bytes(b"truncated")
    with pytest.raises(ValueError, match="OBJECT_MISMATCH"):
        tool.prepare(src, key, x)
    assert not x.exists()


def test_even_matching_private_and_db_cannot_change_binding_or_prefix(
    tmp_path, monkeypatch
):
    src, key, x, _ = _trial(tmp_path, monkeypatch)
    private = src / "run-private.json"
    original = json.loads(private.read_bytes())
    for issue in (
        "home",
        "trigger",
        "wrong_time",
        "identity",
        "missing",
        "latency",
        "ack",
    ):
        row = deepcopy(original)
        arm = row["recovery"]["anchor"]
        shot = arm["round"]
        if issue == "home":
            arm["restored"] = False
        elif issue == "trigger":
            shot["trigger_verified"] = True
        elif issue == "wrong_time":
            shot["failed_times"][-1] = shot["failed_times"][-1].replace(
                "51190", "51000"
            )
        elif issue == "identity":
            shot["members"][next(iter(shot["receivers"]))] = "a" * 16
        elif issue == "missing":
            shot["failed_times"].pop()
        elif issue == "latency":
            shot["tx_latency"][-1] = "@ILAT 17 4 1 2 3"
        else:
            shot["tx_status"] = shot["tx_status"].replace("2 2", "2 1")
        private.write_text(encode(row), "utf8")
        with closing(sqlite3.connect(src / "store" / "lab.sqlite")) as cx:
            cx.execute(
                "UPDATE iq_run SET recovery=? WHERE run_id=?",
                (encode(row["recovery"]), key),
            )
            cx.commit()
        with pytest.raises((ValueError, Problem)):
            tool.prepare(src, key, x)
        assert not x.exists()


def test_private_decoder_must_match_each_candidate_and_actual_prefix(
    tmp_path, monkeypatch, capsys
):
    src, key, x, reply = _trial(tmp_path, monkeypatch)
    tool.prepare(src, key, x)
    request = json.loads((x / "request.json").read_bytes())
    with pytest.raises(FileExistsError):
        tool.prepare(src, key, x)
    path = x / "response.json"
    for issue in ("omitted", "fcs", "extra", "slot", "missing"):
        edit = deepcopy(reply)
        rows = edit["receivers"][1]["rows"]
        if issue == "omitted":
            rows.pop()
        elif issue == "fcs":
            rows[0]["frame"] = rows[0]["frame"][:-8] + "00000000"
        elif issue == "extra":
            rows[1].update(
                stage="frame",
                quality=0.97,
                last=rows[1]["first"] + 2560,
                frame=packet(request["tx"], request["round_no"], 2, "D", 1),
            )
        elif issue == "slot":
            rows[0]["first"] += 1
        else:
            rows[0].update(stage="non_he", quality=0, last=0, frame="")
        path.write_text(encode(edit), "utf8")
        if issue == "missing":
            result = tool.inspect(src, key, x)
            assert result["receivers"][1]["missing"] == ["A"]
            assert result["not_queued"] == ["D1", "V", "B"]
        else:
            with pytest.raises(ValueError):
                tool.inspect(src, key, x)
    path.write_text(encode(reply), "utf8")
    next(x.glob("*.iq8")).write_bytes(b"missing")
    with pytest.raises(SystemExit):
        tool.main([str(src), "--run-id", key, "--inspect", str(x)])
    err = capsys.readouterr().err
    assert key not in err and TAG.hex() not in err and tmp_path.name not in err
