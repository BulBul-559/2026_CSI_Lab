"""Locate IQB1 frames from a failed dual capture in a stopped experiment copy.

COPY must contain run-private.json and the matching closed store/ directory.
Use COPY --run-id UUID --prepare NEW_PRIVATE_DIRECTORY, then run the trusted
iq_lab_he_decode there separately. Recheck with --inspect PRIVATE_DIRECTORY.
The handoff contains raw IQ and private identities. Only stdout is a summary.
No Hub, board, decoder or acceptance decision is started by this tool.
"""

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from csi_lab import iq_anchor_archive as archive
from csi_lab import iq_archive
from csi_lab.hardware.iq_anchor import PAIRS, receiver_models
from csi_lab.hardware.iq_tx_latency import observations
from csi_lab.http import Problem
from csi_lab.signal.iq_events import LABELS, SEARCH_US, digest
from csi_lab.store import encode

from . import iq_anchor_report as report
from . import iq_he, iq_partial
from .iq_events import _require
from .iq_wired import _private

_DETECTOR = "dual_ltf"


def _file(path):
    _require(
        path.is_file()
        and path.resolve(strict=True) == path
        and path.stat().st_nlink == 1,
        "LOCAL_COPY_REQUIRED",
    )
    return path


@contextmanager
def _closed_copy(directory):
    # Do not call Store.start/acquire. They create files and may migrate the DB.
    root = directory / "store"
    _require(root.resolve(strict=True) == root, "LOCAL_COPY_REQUIRED")
    db = _file(root / "lab.sqlite")
    with _file(root / ".hub.lock").open("rb") as guard:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(guard.fileno(), msvcrt.LK_NBRLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("STOPPED_COPY_REQUIRED") from exc
        # immutable=1 ignores WAL contents, including newer terminal decisions.
        _require(list(root.glob("lab.sqlite*")) == [db], "CHECKPOINT_REQUIRED")
        with closing(
            sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as cx:
            cx.row_factory = sqlite3.Row
            cx.execute("PRAGMA query_only=ON")
            cx.execute("PRAGMA trusted_schema=OFF")
            _require(
                not cx.execute(
                    "SELECT 1 FROM iq_run WHERE state IN ('queued','recording','stopping') LIMIT 1"
                ).fetchone(),
                "STOPPED_COPY_REQUIRED",
            )
            yield SimpleNamespace(root=root), cx


def _failure(run):
    recovery = run["recovery"]
    arm = recovery["anchor"]
    shot = arm["round"]
    _require(
        run["state"] == "incomplete"
        and run["error"] == "IQ_ANCHOR_TRIGGER_UNVERIFIED"
        and not run["reviews"]
        and set(recovery) == {"recovery", "anchor"}
        and recovery["recovery"] == "confirmed"
        and all(arm[k] is True for k in ("reserved", "restored", "storage_confirmed"))
        and all(arm[k] is False for k in (*archive._FALSE, "trigger_verified"))
        and "archive_sha256" not in arm
        and not shot.get("stop_unconfirmed")
        and shot["times"] == []
        and shot["trigger_verified"] is False,
        "EXPLICIT_FAILURE_REQUIRED",
    )
    plan = archive._binding(run, arm)
    before = run["snapshot"]["preflight"]["initial"]["before"]
    after, tx = arm["after"], plan["tx"]
    _require(
        set(before) == set(after)
        and after[tx] == {"boot": before[tx]["boot"], "op": before[tx]["last_op"]}
        and all(
            archive._hex(after[m]["boot"], 16)
            and archive._hex(after[m]["op"], 16)
            and after[m]["op"] != arm["switch"][m]["op"]
            and len({before[m]["boot"], arm["switch"][m]["boot"], after[m]["boot"]})
            == 3
            for m in plan["rx"]
        ),
        "UNCONFIRMED_RETURN",
    )
    failure = report._failed_tx(shot, plan)
    _require(
        failure
        and failure["evidence"] == "bound"
        and list(failure["events"])[:2] == ["R", "A"]
        and observations(shot, plan["schedule_us"], verified=False, failure=failure)[
            "status"
        ]
        != "rejected",
        "UNBOUND_PREFIX",
    )
    return plan, shot, failure


def _read_copy(directory, run_id):
    _require(str(UUID(run_id)) == run_id, "INVALID_RUN_ID")
    private = _file(directory / "run-private.json")
    _require(private.stat().st_size <= 8 * 1024 * 1024, "INVALID_PRIVATE_RECORD")
    source = private.read_bytes()
    saved = json.loads(source, object_pairs_hook=iq_he._unique)
    _require(saved["run_id"] == run_id, "RUN_MISMATCH")
    with _closed_copy(directory) as (store, cx):
        run = iq_archive.result(cx, run_id)
        _require(
            {"recovery", "segments"} <= saved.keys()
            and all(
                encode(saved[k]) == encode(run[k]) for k in run.keys() & saved.keys()
            ),
            "RECORD_CHANGED",
        )
        plan, shot, failure = _failure(run)
        _require([s["lane"] for s in run["segments"]] == [1, 2], "BOTH_LANES_REQUIRED")
        samples = {}
        for mac, seg in zip(plan["rx"], run["segments"], strict=True):
            sha = seg["metadata"]["sha256"]
            _require(re.fullmatch("[a-f0-9]{64}", sha), "INVALID_DIGEST")
            obj = f"objects/{sha[:2]}/{sha}"
            _require(
                cx.execute(
                    "SELECT 1 FROM asset WHERE asset_id=? AND relative_path=? AND size_bytes=?",
                    (seg["asset_id"], obj, 2 * PAIRS),
                ).fetchone()
                and _file(store.root / obj).stat().st_size == 2 * PAIRS,
                "OBJECT_MISMATCH",
            )
            samples[mac] = archive.load_lane(store, cx, run, seg)
    _require(len(set(samples.values())) == 2, "DUPLICATE_RX_BYTES")
    return plan, shot, failure, samples, digest(source)


def _request(directory, run_id, exchange):
    plan, shot, failure, samples, sha = _read_copy(directory, run_id)
    request = {
        "schema_version": 1,
        "purpose": iq_partial._SCOPE,
        "detector": _DETECTOR,
        "source_sha256": sha,
        "tx": plan["tx"],
        "run_id": shot["run_id"],
        "round_no": shot["round_no"],
        "plan_hash": shot["plan_hash"],
        "receivers": [
            {
                "mac": mac,
                "model": model,
                "boot_id": shot["members"][mac],
                "path": str(exchange / f"{mac}.iq8"),
                "sha256": digest(samples[mac]),
                "candidates": iq_he._candidates(samples[mac], detector=_DETECTOR),
            }
            for mac, model in zip(plan["rx"], receiver_models(plan), strict=True)
        ],
    }
    return request, samples, failure, {"plan": plan, "round": shot}


def prepare(directory, run_id, exchange):
    directory, exchange = iq_partial._paths(directory, exchange)
    request, samples, _, _ = _request(directory, run_id, exchange)
    exchange.mkdir(mode=0o700, exist_ok=False)
    for mac, raw in samples.items():
        _private(exchange / f"{mac}.iq8", raw)
    _private(exchange / "request.json", request)
    return {
        "scope": iq_partial._SCOPE,
        "detector": _DETECTOR,
        "prepared": True,
        "candidate_counts": [len(s["candidates"]) for s in request["receivers"]],
    }


def inspect(directory, run_id, exchange):
    directory, exchange = iq_partial._paths(directory, exchange)
    request, samples, failure, result = _request(directory, run_id, exchange)
    _require(
        exchange.is_dir()
        and {p.name for p in exchange.iterdir()}
        == {"request.json", "response.json", *(f"{m}.iq8" for m in samples)},
        "ISOLATED_EXCHANGE_REQUIRED",
    )
    _require(
        encode(iq_he._read(_file(exchange / "request.json"))) == encode(request),
        "REQUEST_CHANGED",
    )
    for mac, raw in samples.items():
        path = _file(exchange / f"{mac}.iq8")
        _require(
            path.stat().st_size == len(raw) and path.read_bytes() == raw,
            "EXCHANGE_BYTES_CHANGED",
        )
    decoded = iq_he._evidence(
        request, samples, iq_he._read(_file(exchange / "response.json"))
    )
    nominal = {
        k: t for k, t in zip(LABELS, result["plan"]["schedule_us"], strict=True) if t
    }
    events = {
        k: (seq, nominal[k]) for seq, k in enumerate(failure["events"]) if k != "R"
    }
    receivers = []
    for src in request["receivers"]:
        mac = src["mac"]
        frames = decoded["receivers"][mac]["frames"]
        receivers.append(
            iq_partial._locations(src, samples[mac], frames, events, result)
        )
    return {
        "scope": iq_partial._SCOPE,
        "detector": _DETECTOR,
        "failure_stage": failure["stage"],
        "failure_reason": failure["reason"],
        "not_queued": [k for k in nominal if k not in events],
        "index_basis": "zero-based sample pairs on each receiver clock, end exclusive",
        "delta_basis": "preamble start minus nominal slot, no timing correction",
        "slot_tolerance_us": SEARCH_US,
        "receivers": receivers,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("copy", type=Path)
    parser.add_argument("--run-id", required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path)
    action.add_argument("--inspect", type=Path)
    args = parser.parse_args(argv)
    try:
        result = (prepare if args.prepare else inspect)(
            args.copy, args.run_id, args.prepare or args.inspect
        )
    except (*report.INVALID, sqlite3.Error, Problem):
        parser.error(
            "Invalid or active experiment copy, unbound failed round or changed decoder exchange"
        )
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
