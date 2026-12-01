"""
Closing a period in two steps (mixed into RiskService).

1. Prepare: calculates the figures with the fixed method (see domain/closing.py), which can take
   minutes, and stores them as a run. It changes no period and holds no lock while calculating.
   A job in the storage makes sure only one process prepares at a time; everyone can see how far
   it is. A job that has not been heard from for a while (its process was stopped) can be taken
   over, and then the old one can no longer store anything.
2. Close: quick. Under the write lock, the current data, method and package versions must be
   exactly those of a prepared run, and the figures are frozen under that same lock.

A P99 that could not be calculated accurately enough stops the closing, unless exactly those
figures of exactly that run are accepted with a reason. That is recorded with the run and in the
audit log. A disagreement between the two engines can never be accepted: there is no run then.
"""

import copy
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ..domain import analytic, audit, closing, risk_model
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AnalysisRun, ClosingJob, ReportingPeriod, Risk, new_id
from ..domain.periods import parse_period
from .core import ServiceCore, _now, _package_version

JOB_ID = "closing"
STALE_SECONDS = 900    # no sign of life for this long: the job can be taken over
BEAT_SECONDS = 2.0     # how often a job reports at most


class PreparationStopped(ConflictError):
    """The calculation was stopped (e.g. RiskMesh is closing); it can be started again."""


class UncertainFigures(ConflictError):
    """Some figures must be accepted, with a reason, before the period can be closed."""

    def __init__(self, run: AnalysisRun, figures: List[Dict[str, Any]]):
        self.run_id = run.id
        self.figures = figures
        shown = "; ".join(describe_uncertain(f) for f in figures[:10])
        more = f" and {len(figures) - 10} more" if len(figures) > 10 else ""
        super().__init__(f"These figures could not be calculated accurately enough: {shown}{more}. "
                         "To close the period anyway, an administrator must accept exactly these figures "
                         "and give a reason.")


def describe_uncertain(f: Dict[str, Any]) -> str:
    when = "before" if f["basis"] == "inherent" else "after"
    share = f" ({f['relative_error']:.1%})" if f.get("relative_error") is not None else ""
    return (f"{f['figure'].upper()} of {f['name']} {when} controls: {f['value']:,.0f} "
            f"+/- {f['standard_error']:,.0f}{share}")


class Closing(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _scoped_risks(self, unit_id: Optional[str]) -> List[Risk]: ...
        def _scoped_engine(self, risks: List[Risk], unit_id: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _open_units(self) -> List[Any]: ...
        def correlation_pairs(self, risk_ids: Any = None) -> List[Any]: ...
        def analysis_fingerprint(self, params: Dict[str, Any]) -> str: ...
        def _store_run(self, fingerprint: str, mode: str, engine: str, params: Dict[str, Any],
                       report: Dict[str, Any], duration_ms: float, label: Optional[str]) -> Optional[AnalysisRun]: ...

    # -- the run ------------------------------------------------------------------------------

    @staticmethod
    def closing_params() -> Dict[str, Any]:
        """Everything the figures depend on besides the data: a change of any of it needs a new run."""
        return {"mode": "compare", "engine": "closing", "unit_id": None, "method": closing.METHOD,
                "block_years": closing.BLOCK_YEARS, "stages": list(closing.STAGES), "target": closing.TARGET,
                "control_blocks": closing.CONTROL_BLOCKS, "control_level": closing.CONTROL_LEVEL,
                "monte_carlo_version": risk_model.ENGINE_VERSION, "analytic_version": analytic.ENGINE_VERSION,
                "package_version": _package_version(), "versions": closing.versions()}

    def closing_run(self) -> Optional[AnalysisRun]:
        """The prepared run that fits the data, the method and the versions as they are now."""
        fingerprint = self.analysis_fingerprint(self.closing_params())
        runs = [r for r in self.repo.list(AnalysisRun, fingerprint=fingerprint) if r.engine == "closing"]
        return max(runs, key=lambda r: r.number) if runs else None

    def calculate_closing(self, progress: Optional[closing.Progress] = None) -> Dict[str, Any]:
        """The figures of the data as it is now; nothing is stored."""
        risks = self._scoped_risks(None)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        units = {u.id: u.to_dict() for u in self._open_units()}
        return closing.calculate(self._scoped_engine(risks, None), units,
                                 self.correlation_pairs([r.id for r in risks]), progress)

    def prepare_closing(self, stop: Optional[Callable[[], bool]] = None,
                        report_progress: Optional[Callable[[int, str], None]] = None) -> AnalysisRun:
        """
        Returns the run that fits the current data, and calculates it first if there is none.
        `stop` is asked after each block; `report_progress` gets the blocks done and what is being done.
        """
        token = self.begin_closing()
        if token is None:
            run = self.closing_run()
            if run is None:
                raise ConflictError("The data was changed just now. Prepare the closing again.")
            return run
        return self.run_closing_job(token, stop, report_progress)

    def begin_closing(self) -> Optional[str]:
        """Registers the job, so everyone can see it; returns its token, or None if a run is ready."""
        if self.closing_run() is not None:
            return None
        token = new_id()
        self._start_closing_job(token)
        return token

    def abandon_closing_job(self, token: str, error: str) -> None:
        """For a job that was registered but is not going to run."""
        self._end_closing_job(token, None, error)

    def run_closing_job(self, token: str, stop: Optional[Callable[[], bool]] = None,
                        report_progress: Optional[Callable[[int, str], None]] = None) -> AnalysisRun:
        """Does the work of a job registered with begin_closing(); whatever happens, the job is ended."""
        try:
            self._beat_closing_job(token, 0, "starting")  # it may have waited for a free thread
            run = self.closing_run()  # another process may just have finished it
            if run is None:
                run = self._calculate_and_store(token, stop, report_progress)
            else:
                self._end_closing_job(token, run.id, None)
            return run
        except BaseException as e:
            # whatever happened (also Ctrl+C), the next one must not have to wait for this job
            self._end_closing_job(token, None, str(e) or type(e).__name__)
            raise

    def _calculate_and_store(self, token: str, stop: Optional[Callable[[], bool]],
                             report_progress: Optional[Callable[[int, str], None]]) -> AnalysisRun:
        params = self.closing_params()
        fingerprint = self.analysis_fingerprint(params)
        done, last = 0, time.monotonic()

        def progress(blocks: int, what: str) -> None:
            nonlocal done, last
            done += blocks
            if stop is not None and stop():
                raise PreparationStopped("The calculation was stopped. Prepare the closing again.")
            if report_progress is not None:
                report_progress(done, what)
            if time.monotonic() - last >= BEAT_SECONDS:
                last = time.monotonic()
                self._beat_closing_job(token, done, what)

        started = datetime.now(timezone.utc)
        report = self.calculate_closing(progress)
        duration = (datetime.now(timezone.utc) - started).total_seconds() * 1000
        return self._store_closing_run(token, fingerprint, params, report, round(duration, 1))

    # -- the job (each of these is one write, see WRITE_METHODS) ------------------------------------

    def _job(self) -> Optional[ClosingJob]:
        return self.repo.get(ClosingJob, JOB_ID)

    @staticmethod
    def _job_is_alive(job: ClosingJob) -> bool:
        if job.status != "running":
            return False
        seen = datetime.fromisoformat(job.seen_at)
        return (datetime.now(timezone.utc) - seen).total_seconds() < STALE_SECONDS

    def _start_closing_job(self, token: str) -> None:
        job = self._job()
        if job is not None and self._job_is_alive(job):
            raise ConflictError(f"The closing is already being prepared (started by {job.started_by} at "
                                f"{job.started_at[:16].replace('T', ' ')} UTC).")
        self.repo.save(ClosingJob(id=JOB_ID, token=token, status="running", started_by=self.actor,
                                  started_at=_now(), seen_at=_now()))

    def _own_job(self, token: str) -> ClosingJob:
        job = self._job()
        if job is None or job.token != token or job.status != "running":
            raise ConflictError("Another process has taken over the preparation of the closing.")
        return job

    def _beat_closing_job(self, token: str, done: int, what: str) -> None:
        job = self._own_job(token)
        job.seen_at, job.done, job.step = _now(), done, what
        self.repo.save(job)

    def _end_closing_job(self, token: str, run_id: Optional[str], error: Optional[str]) -> None:
        """Does nothing if another process has taken over, or the job was already ended."""
        job = self._job()
        if job is None or job.token != token or job.status != "running":
            return
        job.status, job.seen_at = "failed" if error else "done", _now()
        job.run_id, job.details = run_id, error[:2000] if error else None
        self.repo.save(job)

    def _store_closing_run(self, token: str, fingerprint: str, params: Dict[str, Any], report: Dict[str, Any],
                           duration_ms: float) -> AnalysisRun:
        self._own_job(token)
        run = self._store_run(fingerprint, "compare", "closing", params, report, duration_ms, None)
        if run is None:
            raise ConflictError("The data was changed while the closing was being prepared. Prepare it again.")
        self._end_closing_job(token, run.id, None)
        return run

    def closing_status(self) -> Dict[str, Any]:
        """
        Whether a period can be closed now. `state` is ready (there is a run that fits the current
        data), running, failed, interrupted (its process was stopped) or missing.
        """
        run, job = self.closing_run(), self._job()
        out: Dict[str, Any] = {"state": "missing", "method": closing.METHOD, "run": None, "uncertain": [],
                               "job": None}
        if job is not None:
            out["job"] = {"started_by": job.started_by, "started_at": job.started_at, "seen_at": job.seen_at,
                          "done": job.done, "step": job.step,
                          "least": 2 * (closing.CONTROL_BLOCKS + closing.STAGES[0]),
                          "most": 2 * (closing.CONTROL_BLOCKS + closing.STAGES[-1]),
                          "error": job.details if job.status == "failed" else None}
        if run is not None:
            out.update(state="ready", uncertain=run.report["closing"]["uncertain"],
                       run={"id": run.id, "number": run.number, "created_at": run.created_at,
                            "created_by": run.created_by, "blocks": run.report["closing"]["blocks"]})
        elif job is not None and job.status == "running":
            out["state"] = "running" if self._job_is_alive(job) else "interrupted"
        elif job is not None and job.status == "failed":
            out["state"] = "failed"
        return out

    # -- closing --------------------------------------------------------------------------------

    def _check_accepted(self, run: AnalysisRun, accept: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """What to record about accepted figures (None if there are none to accept)."""
        uncertain = run.report["closing"]["uncertain"]
        if accept is None:
            if uncertain:
                raise UncertainFigures(run, uncertain)
            return None
        reason = str(accept.get("reason") or "").strip()
        if accept.get("run_id") != run.id or sorted(accept.get("figures") or []) != sorted(u["id"] for u in uncertain):
            raise ConflictError("The accepted figures are not those of the current calculation. Look at them again.")
        if not uncertain:
            return None
        if len(reason) < 10:
            raise ValidationError("Give a reason (at least 10 characters) for accepting the uncertain figures.")
        return {"figures": uncertain, "reason": reason[:1000], "by": self.actor, "at": _now()}

    def _record_accepted(self, run: AnalysisRun, period: ReportingPeriod, accepted: Dict[str, Any]) -> None:
        report = copy.deepcopy(run.report)
        report["closing"].setdefault("accepted", []).append({"period": period.key, **accepted})
        run.report, run.updated_at = report, _now()
        self.repo.save(run)
        shown = "; ".join(describe_uncertain(f) for f in accepted["figures"])
        self._audit("ACCEPT", run.kind, run.id,
                    f"uncertain figures accepted for period {period.key} (run #{run.number}): {shown}. "
                    f"Reason: {accepted['reason']}",
                    changes={"accepted": [None, [f["id"] for f in accepted["figures"]]]})

    def _reproduce_closing(self, run: AnalysisRun, meta: Dict[str, Any]) -> Dict[str, Any]:
        """Calculates a closing run again, if this is the same method with the same versions."""
        now = self.closing_params()
        if run.params != now:
            changed = sorted(k for k in {*run.params, *now} if run.params.get(k) != now.get(k))
            return {"run": meta, "reproducible": None,
                    "message": "This run was made with another method or other package versions "
                               f"({', '.join(changed)}), which can give other figures. The stored report is "
                               "still what was reported at the time."}
        stored = copy.deepcopy(run.report)
        stored["closing"].pop("accepted", None)  # added when a period was closed; not a result
        same = audit.sha256(self.calculate_closing()) == audit.sha256(stored)
        return {"run": meta, "reproducible": same,
                "message": "Recalculation gives exactly the stored result." if same else
                           "Recalculation differs from the stored result."}

    @staticmethod
    def _parse_open_period(key: str, existing: List[ReportingPeriod]):
        parsed = parse_period(key)
        if existing and existing[0].status == "closed":
            raise ConflictError(f"Period {parsed[0]} is already closed (reopen it first to close it again).")
        return parsed


CLOSING_WRITE_METHODS = ("_start_closing_job", "_beat_closing_job", "_end_closing_job", "_store_closing_run")
