"""Independent offline verification of an already sealed dual IQ round.

Only a local configuration may select an executable. A request names a run,
never a path, a decoder result, or a board. No radio lease is held here.
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from fastapi import APIRouter, Request

from . import iq_archive as archive
from .http import Body, Change, Problem, command, match, require
from .store import digest, emit, encode, now, rows, uid

router = APIRouter()
log = logging.getLogger(__name__)
_INTERRUPTED = "离线解码已中断，原件已保留。可重新解码，无需重新发射。"
_INVALID = "双收原件、回执或解码证据不一致，请检查原记录。"
_UNPROVEN = "未能在两路中确认同一轮的所有业务帧。原件已保留。"
_FAILED = "离线解码未完成，请检查本机 MATLAB 与 WLAN Toolbox。"
_WRITE_FAILED = "解码结果未能保存。请检查本机存储后重新解码，无需重新发射。"


def _sealed(data):
    expected = data.get("archive_sha256")
    return bool(
        expected
        and expected
        == digest(encode({k: v for k, v in data.items() if k != "archive_sha256"}))
    )


def eligible(run):
    recovery = run["recovery"]
    arm = recovery.get("anchor", {})
    return (
        run["state"] in ("pending_review", "accepted", "rejected")
        and run["snapshot"].get("preflight", {}).get("readout") == "anchor"
        and not run["error"]
        and recovery.get("recovery") == "confirmed"
        and arm.get("trigger_verified") is True
        and arm.get("storage_confirmed") is True
        and arm.get("restored") is True
        and _sealed(arm)
    )


def running(run):
    status = run["recovery"].get("decode_status")
    return isinstance(status, dict) and status.get("state") == "running"


def describe(run, *, enabled, local):
    if not eligible(run):
        return None
    snap, recovery = run["snapshot"], run["recovery"]
    required = snap["bench"]["station"]["required"]
    status = recovery.get("decode_status", {})
    proof = recovery.get("decode")
    view = {"required": required, "can_start": False, "can_accept": False}
    if "decode" in recovery:
        from .signal.iq_events import alignment_issue

        # Display only persisted evidence. Review and export independently
        # re-read both assets and verify all intervals and the fitted markers.
        if not (
            isinstance(proof, dict)
            and proof.get("run_id") == run["run_id"]
            and proof.get("archive_sha256") == recovery["anchor"]["archive_sha256"]
            and proof.get("same_event_verified") is True
            and digest(encode({k: v for k, v in proof.items() if k != "proof_sha256"}))
            == proof.get("proof_sha256")
        ):
            return dict(view, state="failed", error=_INVALID)
        return dict(
            view,
            state="verified",
            same_event_verified=True,
            can_accept=required == "same_event" and run["state"] == "pending_review",
            relative_fit_supported=proof["relative_fit_supported"],
            alignment=alignment_issue(proof["alignment"])
            | {
                k: v
                for k, v in proof["alignment"].items()
                if k in ("fit", "common_samples")
            },
            orders=[proof["receivers"][lane["mac"]]["order"] for lane in snap["lanes"]],
            targets=[
                f"D{i + 1}" for i in range(len(snap["bench"]["station"]["slots_us"]))
            ],
        )
    if not isinstance(status, dict):
        return dict(view, state="failed", error=_INVALID)
    if running(run):
        return dict(view, state="running")
    view["can_start"] = local and enabled and run["state"] == "pending_review"
    if status.get("state") == "failed":
        return dict(view, state="failed", error=status.get("error") or _INVALID)
    return dict(view, state="ready" if enabled else "unavailable")


def _save(cx, run, kind):
    version = cx.execute(
        """UPDATE iq_run SET recovery=?,version=version+1,updated_at=?
        WHERE run_id=? RETURNING version""",
        (encode(run["recovery"]), now(), run["run_id"]),
    ).fetchone()[0]
    if kind:
        emit(cx, kind, run["run_id"], version)
    return version


def recover(cx):
    """A restart never re-runs external software or changes a radio."""
    for row in rows(
        cx,
        """SELECT run_id, recovery FROM iq_run WHERE state='pending_review'
        AND CASE WHEN json_valid(recovery)
            THEN json_extract(recovery,'$.decode_status.state') END='running'""",
    ):
        row["recovery"] = json.loads(row["recovery"])
        row["recovery"]["decode_status"] = {"state": "failed", "error": _INTERRUPTED}
        _save(cx, row, "iq.decode_failed")


class DecodeService:
    def __init__(self, store, executable=None):
        self.store = store
        self.executable = None
        if executable is not None:
            path = Path(executable)
            if (
                not path.is_absolute()
                or not path.is_file()
                or path.name.lower() not in ("matlab.exe", "matlab")
            ):
                raise ValueError("请为 IQ 离线解码指定本机 MATLAB 可执行文件的绝对路径")
            self.executable = path.resolve()
        self.stopping = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="iq-decode")

    @property
    def enabled(self):
        return self.executable is not None and not self.stopping.is_set()

    def close(self):
        self.stopping.set()
        self.pool.shutdown(wait=True)

    def prepare(self, cx, run, *, automatic=False):
        if not self.enabled:
            if automatic:
                return None  # Shutdown must not roll back a completed capture.
            raise Problem(409, "IQ_DECODE_UNAVAILABLE", "本机未启用独立解码")
        require(
            run["state"] == "pending_review"
            and eligible(run)
            and not running(run)
            and "decode" not in run["recovery"],
            409,
            "IQ_DECODE_STATE",
            "仅可核验完整、未确认同帧的待审核双收记录",
        )
        job = uid()
        run["recovery"]["decode_status"] = {
            "state": "running",
            "job_id": job,
            "started_at": now(),
        }
        version = _save(cx, run, "iq.decoding" if automatic else None)
        return run["run_id"], job, version

    def submit(self, key, job, version):
        try:
            self.pool.submit(self._run, key, job, version)
        except RuntimeError:
            self._finish(key, job, version, error=_INTERRUPTED)

    def _current(self, cx, key, job, version):
        run = archive.detail(cx, key)
        if (
            run["state"] == "pending_review"
            and run["version"] == version
            and running(run)
            and run["recovery"]["decode_status"]["job_id"] == job
        ):
            return run
        return None

    def _finish(self, key, job, version, **result):
        try:
            self._persist(key, job, version, **result)
        except Exception as exc:  # noqa: BLE001 - the transaction may have rolled back
            log.error("IQ decode write failed for %s (%s)", key, type(exc).__name__)
            # Never retry the verdict or re-run MATLAB. A separate transaction
            # may retire only the exact, still-running ticket.
            try:
                self._persist(key, job, version, error=_WRITE_FAILED)
            except Exception as failure:  # noqa: BLE001 - startup recovery remains available
                log.error(
                    "IQ decode ticket %s not closed (%s)", job, type(failure).__name__
                )

    def _persist(
        self, key, job, version, *, proof=None, error=None, source=None, parts=None
    ):
        with self.store.transaction(True) as cx:
            run = self._current(cx, key, job, version)
            if run is None:
                return
            if self.stopping.is_set():
                error = _INTERRUPTED
            elif not error:
                from .iq_anchor_archive import decode_input

                # The input may have changed during an external process.
                # Recheck it in the same transaction as the verdict.
                try:
                    if (
                        source != run
                        or not eligible(run)
                        or decode_input(self.store, cx, run) != parts
                    ):
                        error = _INVALID
                except (ValueError, Problem, OSError):
                    error = _INVALID
            if error:
                run["recovery"]["decode_status"] = {"state": "failed", "error": error}
                _save(cx, run, "iq.decode_failed")
            else:
                run["recovery"].pop("decode_status")
                run["recovery"]["decode"] = proof
                _save(cx, run, "iq.decoded")

    def _run(self, key, job, version):
        error = None
        run = proof = parts = None
        try:
            from . import iq_he_decoder
            from .iq_anchor_archive import decode_input

            if self.stopping.is_set():
                return self._finish(key, job, version, error=_INTERRUPTED)
            with self.store.transaction() as cx:
                run = self._current(cx, key, job, version)
                if run is None:
                    return
                parts = decode_input(self.store, cx, run)
            proof = iq_he_decoder.decode(self.executable, run, parts)
            iq_he_decoder.verify(run, parts, proof)
        except Problem:
            error = _INVALID
        except ValueError as exc:
            error = (
                _FAILED if str(exc).startswith(("DECODER_", "MATLAB_")) else _UNPROVEN
            )
        except Exception as exc:  # noqa: BLE001 - do not strand a running job if the decoder crashes
            # Paths, MATLAB diagnostics and MPDUs do not belong in the UI or DB.
            log.error("IQ decoder failed for %s (%s)", key, type(exc).__name__)
            error = _FAILED
        self._finish(
            key, job, version, proof=proof, error=error, source=run, parts=parts
        )


@router.post("/runs/{run_id}/decode")
def start_decode(request: Request, run_id: str, body: Body):
    service = request.app.state.iq_recording.decoder
    ticket = None

    def apply(cx, _):
        nonlocal ticket
        run = archive.detail(cx, run_id)
        match(request, run)
        ticket = service.prepare(cx, run)
        return Change(
            "iq.decoding",
            run_id,
            {"run_id": run_id, "state": "running", "version": ticket[2]},
            202,
        )

    reply = command(request, body, apply, admin=True)
    if ticket:
        service.submit(*ticket)
    return reply
