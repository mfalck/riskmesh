"""
Closing a period in two steps (mixed into RiskService).

1. Prepare: calculates the figures with the fixed method (see domain/closing.py), which can take
   minutes or longer, and stores them as a run. It changes no period and holds no lock while
   calculating.
2. Close: quick. Under the write lock, the current data, method and package versions must be
   exactly those of a prepared run, and the figures are frozen under that same lock.

A closing run can also be reproduced: calculated again and compared. That is just as heavy. A job
in the storage makes sure that only one such calculation, of either kind, is done at a time by all
processes that use this storage. Everyone can see how far it is, and it can be stopped during a
block. A job that has not been heard from for a while (its process was stopped) can be taken over,
and then the old one can no longer store anything. A reproduction changes no period and no
report: its result is kept in the job.

Some uncertain figures (see MUST_ACCEPT in domain/closing.py) stop the closing, unless exactly
those figures of exactly that run are accepted with a reason. That is recorded with the run and in
the audit log. A disagreement between the two engines can never be accepted: there is no run then.
The other uncertain figures are marked wherever they are shown.
"""

import copy
import json
import time
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, ContextManager, Dict, List, Optional

from ..domain import analytic, audit, closing, pooled, risk_model
from ..domain.dependence import Copula
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AnalysisRun, ClosingJob, ReportingPeriod, Risk, User, new_id
from ..domain.periods import parse_period
from .core import ServiceCore, _now, _package_version

JOB_ID = "closing"
STALE_SECONDS = 900    # no sign of life for this long: the job can be taken over
BEAT_SECONDS = 2.0     # how often a job reports at most (it can do so many times during a block)
# settings of a run that do not decide its method: with others it is recalculated, and a difference is shown
SURROUNDINGS = frozenset(("package_version", "versions"))
LATE_DAYS = 62         # a period closed longer after its end than this (two months) is closed late
ODD_TIMES_NEED_A_REASON = True


def _said(package: str, versions: Optional[Dict[str, str]]) -> str:
    return ", ".join([f"RiskMesh {package or 'unknown'}"] + [f"{k} {v}" for k, v in sorted((versions or {}).items())])


def _largest_deviation(old: Any, new: Any, path: str = "") -> Optional[Dict[str, Any]]:
    """The figure that differs most, as a share of the old one; None if something else than figures differs."""
    if isinstance(old, dict) and isinstance(new, dict) and old.keys() == new.keys():
        pairs = [(old[k], new[k], f"{path}.{k}" if path else str(k)) for k in old]
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        pairs = [(a, b, f"{path}[{i}]") for i, (a, b) in enumerate(zip(old, new))]
    elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (old, new)):
        return {"figure": path, "stored": old, "now": new, "share": abs(new - old) / max(abs(old), abs(new), 1e-300)}
    else:
        return None
    found = [_largest_deviation(a, b, p) for a, b, p in pairs if a != b]
    return None if not found or None in found else max((f for f in found if f), key=lambda f: f["share"])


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
    when += " controls and insurance" if f["basis"] == "net" else " controls"
    text = f"{f['figure'].upper()} of {f['name']} {when}: {f['value']:,.0f} "
    if "standard_error" in f:  # accepted in a period closed with closing-1
        share = f" ({f['relative_error']:.1%})" if f.get("relative_error") is not None else ""
        return f"{text}+/- {f['standard_error']:,.0f}{share}"
    low, high = ("unknown" if v is None else f"{v:,.0f}" for v in (f["low"], f["high"]))
    return f"{text}(99.9% interval: {low} to {high})"


class Closing(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        copula: Any   # dependence.Copula, see RiskService.copula
        def _with_copula(self, copula: Any) -> ContextManager[None]: ...
        def effects_left(self) -> List[Dict[str, Any]]: ...
        def assurance_due(self) -> List[Dict[str, Any]]: ...
        def _scoped_risks(self, unit_id: Optional[str]) -> List[Risk]: ...
        def _scoped_engine(self, risks: List[Risk], unit_id: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _open_units(self) -> List[Any]: ...
        def correlation_pairs(self, risk_ids: Any = None) -> List[Any]: ...
        def policy_specs(self, risk_ids: Any = None, status: str = "IN_FORCE") -> List[Dict[str, Any]]: ...
        def analysis_fingerprint(self, params: Dict[str, Any]) -> str: ...
        def _store_run(self, fingerprint: str, mode: str, engine: str, params: Dict[str, Any],
                       report: Dict[str, Any], duration_ms: float, label: Optional[str],
                       inputs: Optional[Dict[str, Any]] = None) -> Optional[AnalysisRun]: ...

    # -- the run ------------------------------------------------------------------------------

    def closing_params(self) -> Dict[str, Any]:
        """Everything the figures depend on besides the data: a change of any of it needs a new run."""
        copula = getattr(self, "copula", None)
        # the copula only when it is not the default, so earlier runs keep their fingerprints
        extra = {} if copula is None or copula.is_default else {"copula": copula.as_dict()}
        return {**extra, "mode": "compare", "engine": "closing", "unit_id": None, "method": closing.METHOD,
                "block_years": closing.BLOCK_YEARS, "stages": list(closing.STAGES), "target": closing.TARGET,
                "control_blocks": closing.CONTROL_BLOCKS, "control_level": closing.CONTROL_LEVEL,
                "tvar_target": closing.TVAR_TARGET, "tvar_largest": closing.TVAR_LARGEST,
                "interval_level": pooled.LEVEL, "must_accept": [list(m) for m in closing.MUST_ACCEPT],
                "piece_events": risk_model.PIECE_EVENTS,
                "monte_carlo_version": risk_model.ENGINE_VERSION, "analytic_version": analytic.ENGINE_VERSION,
                "package_version": _package_version(), "versions": closing.versions()}

    def closing_run(self) -> Optional[AnalysisRun]:
        """The prepared run that fits the data, the method and the versions as they are now."""
        fingerprint = self.analysis_fingerprint(self.closing_params())
        # the method is part of the fingerprint, so this can never be a run of an earlier method
        runs = [r for r in self.repo.list(AnalysisRun, fingerprint=fingerprint)
                if r.engine == "closing" and r.params.get("method") == closing.METHOD]
        return max(runs, key=lambda r: r.number) if runs else None

    def closing_inputs(self) -> Dict[str, Any]:
        """What a closing is calculated from: the risks as the engine reads them, the open units, the correlations, the insurance in force."""
        risks = self._scoped_risks(None)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        return {"risks": self._scoped_engine(risks, None),
                "units": {u.id: u.to_dict() for u in self._open_units()},
                "correlations": [list(p) for p in self.correlation_pairs([r.id for r in risks])],
                "policies": self.policy_specs([r.id for r in risks])}

    def calculate_closing(self, progress: Optional[closing.Progress] = None,
                          inputs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The figures of the data as it is now (or of the inputs a run kept); nothing is stored."""
        inputs = inputs if inputs is not None else self.closing_inputs()
        return closing.calculate(copy.deepcopy(inputs["risks"]), copy.deepcopy(inputs["units"]),
                                 [tuple(p) for p in inputs["correlations"]], progress,
                                 copy.deepcopy(inputs.get("policies") or []), self.copula)

    def prepare_closing(self, stop: Optional[Callable[[], bool]] = None,
                        report_progress: Optional[Callable[[int, str], None]] = None) -> AnalysisRun:
        """
        Returns the run that fits the current data, and calculates it first if there is none.
        `stop` is asked many times during each block; `report_progress` gets the number of blocks
        that are done and what is being done, at least every second or so.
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
        self._start_closing_job(token, "prepare", None)
        return token

    def refuse_if_closing_is_busy(self) -> None:
        """Raises ConflictError if a preparation or a reproduction is being calculated."""
        job = self._job()
        if job is not None and self._job_is_alive(job):
            what = "The closing is already being prepared" if job.purpose == "prepare" \
                else "A closing run is being recalculated"
            raise ConflictError(f"{what} (started by {job.started_by} at "
                                f"{job.started_at[:16].replace('T', ' ')} UTC). Only one such calculation "
                                "is done at a time: try again when it is finished.")

    def abandon_closing_job(self, token: str, error: str) -> None:
        """For a job that was registered but is not going to run."""
        self._end_closing_job(token, None, error)

    def run_closing_job(self, token: str, stop: Optional[Callable[[], bool]] = None,
                        report_progress: Optional[Callable[[int, str], None]] = None) -> AnalysisRun:
        """Does the work of a job registered with begin_closing(); whatever happens, the job is ended."""
        try:
            self._beat_closing_job(token, 0, "starting")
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
        with self._with_copula(self.copula):   # one for the settings and the figures, whatever is chosen meanwhile
            return self._calculate_closing_run(token, stop, report_progress)

    def _calculate_closing_run(self, token: str, stop: Optional[Callable[[], bool]],
                               report_progress: Optional[Callable[[int, str], None]]) -> AnalysisRun:
        params = self.closing_params()
        fingerprint = self.analysis_fingerprint(params)
        progress = self._signs_of_life(token, stop, report_progress)
        started = datetime.now(timezone.utc)
        inputs = self.closing_inputs()
        report = self.calculate_closing(progress, inputs)
        duration = (datetime.now(timezone.utc) - started).total_seconds() * 1000
        return self._store_closing_run(token, fingerprint, params, report, round(duration, 1), inputs)

    def _signs_of_life(self, token: str, stop: Optional[Callable[[], bool]],
                       report_progress: Optional[Callable[[int, str], None]]) -> closing.Progress:
        """Called many times during a block: stops, tells and shows in the job that it is alive."""
        done, last, told = 0, time.monotonic(), time.monotonic()

        def progress(blocks: int, what: str) -> None:
            nonlocal done, last, told
            done += blocks
            if stop is not None and stop():
                raise PreparationStopped("The calculation was stopped. Start it again when you need it.")
            now = time.monotonic()
            if report_progress is not None and (blocks or now - told >= 1.0):
                told = now
                report_progress(done, what)
            if now - last >= BEAT_SECONDS:
                last = now
                self._beat_closing_job(token, done, what)

        return progress

    # -- reproducing a closing run -------------------------------------------------------------------

    def is_closing_run(self, run_id: str) -> bool:
        """Reproducing one is a heavy calculation, which needs an administrator."""
        return self._require(AnalysisRun, run_id, "Analysis run").engine == "closing"

    def _copula_of(self, run_id: str) -> Copula:
        """The copula a run was made with."""
        return Copula.from_dict(self._require(AnalysisRun, run_id, "Analysis run").params.get("copula"))

    def reproduction_impossible(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Why a closing run cannot be reproduced now, without calculating anything (None: it can)."""
        with self._with_copula(self._copula_of(run_id)):   # another choice now does not stand in the way
            return self._reproduction_impossible(run_id)

    def _reproduction_impossible(self, run_id: str) -> Optional[Dict[str, Any]]:
        run = self._require(AnalysisRun, run_id, "Analysis run")
        if run.inputs is None and self.analysis_fingerprint(run.params) != run.fingerprint:
            return {"reproducible": None,
                    "message": "The data has changed since this run, so it cannot be recalculated from the "
                               "current data. The stored report is still what was reported at the time."}
        now = self.closing_params()
        changed = sorted(k for k in {*run.params, *now} if run.params.get(k) != now.get(k))
        if set(changed) - SURROUNDINGS:
            return {"reproducible": None,
                    "message": f"This run was made with another method ({', '.join(changed)}), which gives other "
                               "figures. The stored report is still what was reported at the time. To recalculate "
                               "it, use the program it was made with (docs/MODEL.md, Recalculating an old closing)."}
        return None

    def begin_reproduction(self, run_id: str) -> str:
        """Registers the job; returns its token."""
        token = new_id()
        self._start_closing_job(token, "reproduce", run_id)
        return token

    def run_reproduction_job(self, token: str, run_id: str, stop: Optional[Callable[[], bool]] = None,
                             report_progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]:
        """Does the work; whatever happens, the job is ended. Nothing else is changed."""
        with self._with_copula(self._copula_of(run_id)):
            return self._reproduce(token, run_id, stop, report_progress)

    def _reproduce(self, token: str, run_id: str, stop: Optional[Callable[[], bool]],
                   report_progress: Optional[Callable[[int, str], None]]) -> Dict[str, Any]:
        try:
            self._beat_closing_job(token, 0, "starting")
            result = self.reproduction_impossible(run_id)
            kept = self._require(AnalysisRun, run_id, "Analysis run").inputs
            if result is None:
                # from what the run was calculated from, when it kept that; else from the (unchanged) data
                report = json.loads(audit.canonical(
                    self.calculate_closing(self._signs_of_life(token, stop, report_progress), kept)))
                # only if it is still about the same data
                result = self.reproduction_impossible(run_id)
            if result is None:
                run = self._require(AnalysisRun, run_id, "Analysis run")
                stored = copy.deepcopy(run.report)
                stored["closing"].pop("accepted", None)  # added when a period was closed; not a result
                stored = json.loads(audit.canonical(stored))
                old, new = (r["closing"].pop("versions", None) for r in (stored, report))
                same = report == stored
                source = ("from the inputs the run kept" if kept is not None and
                          self.analysis_fingerprint(run.params) != run.fingerprint else "from the current data")
                result = {"reproducible": same,
                          "message": (f"Recalculation {source} gives exactly the stored result." if same else
                                      f"Recalculation {source} differs from the stored result.")}
                if not same:
                    result["deviation"] = worst = _largest_deviation(stored, report)
                    if worst is not None:
                        result["message"] += (f" The largest difference is {worst['share']:.2g} of the figure "
                                              f"({worst['figure']}).")
                program = (run.package_version, old), (_package_version(), new)
                if program[0] != program[1]:
                    result["message"] += (" The method is the same, but the run was made with other versions of the "
                                          f"program or its libraries ({_said(*program[0])}; now {_said(*program[1])}).")
            self._end_closing_job(token, run_id, None, result["reproducible"], result["message"])
            return result
        except BaseException as e:
            self._end_closing_job(token, run_id, str(e) or type(e).__name__)
            raise

    def reproduce_closing_run(self, run_id: str, stop: Optional[Callable[[], bool]] = None,
                              report_progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]:
        """Calculates a closing run again and compares. Takes as long as preparing a closing."""
        result = self.reproduction_impossible(run_id)
        if result is None:
            result = self.run_reproduction_job(self.begin_reproduction(run_id), run_id, stop, report_progress)
        return result

    def reproduction_status(self, run_id: str) -> Dict[str, Any]:
        """
        The latest reproduction of a closing run: `state` is running, done, failed, interrupted or
        none (there was none, or another calculation has been started since).
        """
        self._require(AnalysisRun, run_id, "Analysis run")
        job = self._job()
        if job is None or job.purpose != "reproduce" or job.run_id != run_id:
            return {"state": "none", "reproducible": None, "message": None, "job": None}
        state = job.status if job.status != "running" else "running" if self._job_is_alive(job) else "interrupted"
        return {"state": state, "reproducible": job.reproducible,
                "message": job.details if state in ("done", "failed") else None, "job": self._job_view(job)}

    # -- the job (each of these is one write, see WRITE_METHODS) ------------------------------------

    def _job(self) -> Optional[ClosingJob]:
        return self.repo.get(ClosingJob, JOB_ID)

    @staticmethod
    def _job_is_alive(job: ClosingJob) -> bool:
        if job.status != "running":
            return False
        seen = datetime.fromisoformat(job.seen_at)
        return (datetime.now(timezone.utc) - seen).total_seconds() < STALE_SECONDS

    def _start_closing_job(self, token: str, purpose: str, run_id: Optional[str]) -> None:
        self.refuse_if_closing_is_busy()
        self.repo.save(ClosingJob(id=JOB_ID, token=token, status="running", started_by=self.actor,
                                  started_at=_now(), seen_at=_now(), purpose=purpose, run_id=run_id))

    def _own_job(self, token: str) -> ClosingJob:
        job = self._job()
        if job is None or job.token != token or job.status != "running":
            raise ConflictError("Another process has taken over, because this one had not been heard from for a "
                                "while. Nothing was stored.")
        return job

    def _beat_closing_job(self, token: str, done: int, what: str) -> None:
        job = self._own_job(token)
        job.seen_at, job.done, job.step = _now(), done, what
        self.repo.save(job)

    def _end_closing_job(self, token: str, run_id: Optional[str], error: Optional[str],
                         reproducible: Optional[bool] = None, message: Optional[str] = None) -> None:
        """Does nothing if another process has taken over, or the job was already ended."""
        job = self._job()
        if job is None or job.token != token or job.status != "running":
            return
        job.status, job.seen_at = "failed" if error else "done", _now()
        job.run_id, job.details = run_id, error[:2000] if error else message
        job.reproducible = reproducible
        self.repo.save(job)

    def _store_closing_run(self, token: str, fingerprint: str, params: Dict[str, Any], report: Dict[str, Any],
                           duration_ms: float, inputs: Optional[Dict[str, Any]] = None) -> AnalysisRun:
        self._own_job(token)
        run = self._store_run(fingerprint, "compare", "closing", params, report, duration_ms, None, inputs)
        if run is None:
            raise ConflictError("The data was changed while the closing was being prepared. Prepare it again.")
        self._end_closing_job(token, run.id, None)
        return run

    def closing_status(self) -> Dict[str, Any]:
        """
        Whether a period can be closed now. `state` is ready (there is a run that fits the current
        data), running, failed, interrupted (its process was stopped) or missing. `busy` is true
        while any heavy closing calculation is running, also a reproduction (see `job`).
        `uncertain` are the figures that must be accepted. `also_uncertain` are the others: how
        many, and the first 50 (the report has them all).
        """
        run, job = self.closing_run(), self._job()
        out: Dict[str, Any] = {"state": "missing", "method": closing.METHOD, "run": None, "uncertain": [],
                               "also_uncertain": {"count": 0, "figures": []}, "busy": False, "job": None}
        if job is not None:
            out["job"], out["busy"] = self._job_view(job), self._job_is_alive(job)
        if run is not None:
            must = run.report["closing"]["uncertain"]
            known = {u["id"] for u in must}
            others = [u for u in closing.all_uncertain(run.report) if u["id"] not in known]
            out.update(state="ready", uncertain=must, also_uncertain={"count": len(others), "figures": others[:50]},
                       run={"id": run.id, "number": run.number, "created_at": run.created_at,
                            "created_by": run.created_by, "blocks": run.report["closing"]["blocks"]})
        elif job is not None and job.purpose == "prepare":
            if job.status == "running":
                out["state"] = "running" if self._job_is_alive(job) else "interrupted"
            elif job.status == "failed":
                out["state"] = "failed"
        return out

    @staticmethod
    def _job_view(job: ClosingJob) -> Dict[str, Any]:
        return {"purpose": job.purpose, "started_by": job.started_by, "started_at": job.started_at,
                "seen_at": job.seen_at, "done": job.done, "step": job.step,
                "least": 2 * (closing.CONTROL_BLOCKS + closing.STAGES[0]),
                "most": 2 * (closing.CONTROL_BLOCKS + closing.STAGES[-1]),
                "error": job.details if job.status == "failed" else None}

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
                    changes={"accepted": [None, [f["id"] for f in accepted["figures"]]]},
                    state=audit.state_hash(run))

    def _check_closing_time(self, key: str, start: date, end: date, note: Optional[str]) -> List[str]:
        """
        A period's figures are those of the day it is closed. So one that has not begun has none, and closing
        before it is over, or long after, needs a reason (the note, or the reason for the change) and is marked.
        """
        today = date.today()
        if start > today:
            raise ValidationError(f"Period {key} has not begun (it starts {start.isoformat()}): there is nothing to "
                                  "close yet.")
        if end > today:
            remark = f"Closed {today.isoformat()}, before the period ended ({end.isoformat()})."
        elif (today - end).days > LATE_DAYS:
            remark = (f"Closed {today.isoformat()}, {(today - end).days} days after the period ended: the figures are "
                      "those of the day it was closed, not of the period.")
        else:
            return []
        if ODD_TIMES_NEED_A_REASON and not ((note or "").strip() or (self.reason or "").strip()):
            raise ValidationError(f"{remark} Give the reason as the note; it is kept with the period.")
        return [remark]

    def _check_sources(self, key: str, note: Optional[str]) -> List[str]:
        """
        A closing on data another application keeps needs that data to be fresh: fetched within a month, and
        without effects of controls that are no longer in place. Otherwise it needs a reason and is marked.
        """
        from .management_report import STALE_DAYS, stale_sources
        remarks = [f"Not fetched for more than {STALE_DAYS} days: {x}." for x in stale_sources(self)]
        left = [x["name"] for x in self.effects_left()] if getattr(self, "owned", None) else []
        if left:
            remarks.append(f"Still in the estimates though no longer in place: {', '.join(left)}.")
        due = [x["name"] for x in self.assurance_due()]
        if due:
            remarks.append(f"The conclusion that they work, or an override, has run out since the last sync: {', '.join(due)}.")
        if remarks and not ((note or "").strip() or (self.reason or "").strip()):
            raise ValidationError(f"Period {key}: {' '.join(remarks)} Run `riskmesh sync` first (with "
                                  "--take-out-effects), or give the reason as the note; it is kept with the period.")
        return remarks

    def _check_closer(self, run: AnalysisRun) -> List[str]:
        """With segregation of duties someone else than who prepared the figures closes the period."""
        self._check_duties("closing a period", run.created_by)
        if not self.segregation_of_duties or not self.actor_id:
            return []
        maker = self.created_by(User.kind, self.actor_id)
        return [f"The account of {self.actor}, who closed the period, was created by {maker}, who prepared the "
                "figures."] if maker and maker == run.created_by else []

    @staticmethod
    def _parse_open_period(key: str, existing: List[ReportingPeriod]):
        parsed = parse_period(key)
        if existing and existing[0].status == "closed":
            raise ConflictError(f"Period {parsed[0]} is already closed (reopen it first to close it again).")
        return parsed


CLOSING_WRITE_METHODS = ("_start_closing_job", "_beat_closing_job", "_end_closing_job", "_store_closing_run")
