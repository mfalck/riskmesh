"""
The quantitative views of the desktop application: the profile of one risk (inputs and its loss
curve side by side, as in a spreadsheet), the quantitative heat map, where the expected loss comes
from (treemap and the curve of the sum) and the consequences that are not money.
"""
import functools
from concurrent.futures import Future
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
)

from ..domain.errors import DomainError
from ..services.closing import PreparationStopped
from .charts import BarChart, HeatMapChart, LossCurveChart, TornadoChart, TreemapChart
from .dialogs import ScaleDialog
from .i18n import tr
from .pages import Page, _editor_only, unit_filter_combo, unit_names
from .profile import RiskProfile
from .widgets import DependenceBox, Table, busy, guarded, heading, money, money_spin, often, show_error

# ---------------------------------------------------------------------------

def concentration_text(c: Optional[Dict[str, Any]]) -> str:
    """How concentrated the bad years are, against the expected loss (domain/concentration.py)."""
    if not c or not c["tail"]["risks"]:
        return ""
    tail, mean = c["tail"]["risks"], c["expected_loss"]["risks"]
    text = (f"Concentration: the bad years come from {tail['effective_number']:.1f} effective risks "
            f"(half from {tail['half_count']}, the largest {tail['largest_share']:.0%})")
    if mean:
        text += f", the expected loss from {mean['effective_number']:.1f}"
    return text + "."


class HeatMapPage(Page):
    """The quantitative heat map, with the profile of the risk clicked on it."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Heat map"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.unit.currentIndexChanged.connect(self.refresh)
        self.after = QCheckBox("After controls")
        self.after.setChecked(True)
        self.after.toggled.connect(self.refresh)
        self.units = QCheckBox("Show organisations")
        self.units.setToolTip("Each organisation as a point: its risks' events a year and mean loss per event together")
        self.units.toggled.connect(self.refresh)
        self.appetite = money_spin()
        self.appetite.setSpecialValueText("No appetite line")
        self.appetite.setToolTip("Expected loss a year a single risk may have: the line of the appetite")
        self.appetite.valueChanged.connect(self._appetite)
        self.mode = QComboBox()
        self.mode.addItem("Expected loss", None)
        for level in (90, 95, 99):
            self.mode.addItem(f"Tail: contribution to CVaR {level}%", level)
        self.mode.setToolTip("The tail version splits the CVaR over the risks: exact when the risks are "
                             "independent, else from 50,000 simulated years")
        self.mode.currentIndexChanged.connect(self.refresh)
        self.full = DependenceBox(svc, self.refresh)
        for w in (self.unit, self.mode, self.full, self.after, self.units):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(QLabel("Appetite per risk"))
        bar.addWidget(self.appetite)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.chart = HeatMapChart()
        self.chart.risk_clicked.connect(self.clicked)
        self.profile = RiskProfile(svc)
        self.profile.saved.connect(self.changed)
        split.addWidget(self.chart)
        split.addWidget(self.profile)
        split.setSizes([480, 420])
        self.layout_.addWidget(split, 1)
        self.off_map = QLabel()
        self.off_map.setWordWrap(True)
        self.layout_.addWidget(self.off_map)

    def points(self) -> List[Dict[str, Any]]:
        level = self.mode.currentData()
        result = self.svc.heatmap(residual=self.after.isChecked(), unit_id=self.unit.currentData(),
                                  tail_level=level, n_trials=50_000,
                                  tail_engine="auto" if self.full.isChecked() else "independent")
        points = [p for p in result["points"] if (p.get("on_tail_map") if level else p["on_map"])]
        left_out = len(result["points"]) - len(points)
        lines = [f"{left_out} risk(s) without events or loss are not on the map."] if left_out else []
        tail = result.get("tail")
        if tail:
            lines.append(tail.get("note") or "Exact: the risks are independent, so nothing is simulated.")
            if tail.get("engine") == "monte_carlo":
                lines.append(f"From {tail['n_trials']:,} simulated years; the bars show the 90% interval of "
                             "each contribution.")
            lines.append(concentration_text(tail.get("concentration")))
        self.off_map.setText(" ".join(lines))
        if self.units.isChecked():
            names = unit_names(self.svc)
            by_unit: Dict[str, List[Dict[str, Any]]] = {}
            for p in points:
                by_unit.setdefault(p["business_unit_id"], []).append(p)
            for uid, ps in by_unit.items():
                events = sum(p["events_per_year"] for p in ps)
                loss = sum(p["expected_annual_loss"] for p in ps)
                points.append({"id": f"unit:{uid}", "name": names.get(uid, "?"), "kind": "unit",
                               "events_per_year": events, "expected_annual_loss": loss,
                               "mean_event_loss": loss / events if events else 0.0,
                               "tail_contribution": sum(p.get("tail_contribution") or 0.0 for p in ps)})
        return points

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        self.profile.can_edit = self.can_edit
        self.chart.set_points(guarded(self, self.points) or [], self.appetite.value() or None,
                              tail=self.mode.currentData() is not None)
        self.appetite.setEnabled(self.mode.currentData() is None)
        self.full.setVisible(self.mode.currentData() is not None)
        if self.profile.risk_id:
            try:
                self.svc.get_risk(self.profile.risk_id)
                self.profile.load()
            except Exception:  # the risk was deleted
                self.profile.show_risk(None)

    def _appetite(self, *_: Any) -> None:
        self.chart.appetite = self.appetite.value() or None
        self.chart.update()

    def clicked(self, point_id: str) -> None:
        if point_id.startswith("unit:"):
            self.unit.setCurrentIndex(max(0, self.unit.findData(point_id[5:])))
            return
        self.profile.can_edit = self.can_edit
        self.profile.show_risk(point_id)


# ---------------------------------------------------------------------------

GROUPS = (("Organisation", "unit"), ("Risk type", "category"), ("Risk", "risk"))


class AggregationPage(Page):
    """
    Where the expected annual loss comes from (a treemap by organisation, risk type or risk; click an
    organisation to go down into it), and the curve of the sum of the risks with a lognormal and a
    gamma of the same mean and variance.
    """

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Aggregation"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.unit.currentIndexChanged.connect(self.refresh)
        self.group = QComboBox()
        for label, key in GROUPS:
            self.group.addItem(f"By {label.lower()}", key)
        self.group.currentIndexChanged.connect(self.refresh)
        self.after = QCheckBox("After controls")
        self.after.setChecked(True)
        self.after.toggled.connect(self.refresh)
        self.up = QPushButton("Up one level")
        self.up.clicked.connect(self.go_up)
        for w in (self.unit, self.group, self.after, self.up):
            bar.addWidget(w)
        bar.addStretch(1)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Horizontal)
        self.treemap = TreemapChart()
        self.treemap.item_clicked.connect(self.clicked)
        self.curve = LossCurveChart("Annual loss of the risks together")
        split.addWidget(self.treemap)
        split.addWidget(self.curve)
        split.setSizes([500, 600])
        self.layout_.addWidget(split, 1)
        self.figures = Table(["", "Exact", "Lognormal", "Gamma"], numeric=[1, 2, 3])
        self.figures.setMaximumHeight(170)
        self.layout_.addWidget(self.figures)
        self.note = QLabel("The risks are added up as independent: correlations and drivers' variation are "
                           "left out here (the Analysis page includes them).")
        self.note.setWordWrap(True)
        self.layout_.addWidget(self.note)
        dep = QHBoxLayout()
        self.bounds_label = QLabel("How much does the dependence between the risks matter, and is the simulation "
                                   "steady? The total with independent risks, as modelled and with full "
                                   "correlation (every risk's bad year in the same year).")
        self.bounds_label.setWordWrap(True)
        dep.addWidget(self.bounds_label, 1)
        self.check = QPushButton("Check dependence")
        self.check.clicked.connect(self.check_bounds)
        dep.addWidget(self.check)
        self.layout_.addLayout(dep)
        self.bounds = Table(["", "Mean", "P99", "TVaR 99", "TVaR / P99"], numeric=[1, 2, 3, 4])
        self.bounds.setMaximumHeight(130)
        self.layout_.addWidget(self.bounds)
        self.stronger = Table(["If the risks hang together more", "P90", "Change", "P99", "Change"], numeric=[1, 2, 3, 4])
        self.stronger.setMaximumHeight(160)
        self.stronger.hide()
        self.layout_.addWidget(self.stronger)
        self.bounds_notes = QLabel()
        self.bounds_notes.setWordWrap(True)
        self.layout_.addWidget(self.bounds_notes)

    def check_bounds(self) -> None:
        with busy():
            r = guarded(self, lambda: self.svc.dependence_bounds(self.after.isChecked(), self.unit.currentData()))
        if r:
            self.show_bounds(r)

    def show_bounds(self, r: Dict[str, Any]) -> None:
        names = {"independent": "Independent risks", "modelled": "As modelled", "full_correlation": "Full correlation"}
        rows = []
        for key in ("independent", "modelled", "full_correlation"):
            row = r["rows"][key]
            label = names[key] + (" (simulated)" if row.get("source") == "simulation" else "")
            rows.append([label, money(row["mean"]), money(row["var"]), money(row["tvar"]),
                         f"{row['tail_ratio']:.2f}" if row["tail_ratio"] is not None else ""])
        colors = {(i, 4): "#fecaca" for i, key in enumerate(("independent", "modelled", "full_correlation"))
                  if (r["rows"][key]["tail_ratio"] or 0) > 2}
        self.bounds.fill(rows, colors=colors)
        more = r.get("stronger")
        self.stronger.setVisible(bool(more))
        if more:
            self.stronger.fill([
                [f"As stated{' (simulated)' if more['source'] == 'simulation' else ''}" if not s["share"] else f"{s['share']:.0%} of the way to always together",
                 *(x for k in ("p90", "p99") for x in (money(s[k]), "" if not s["share"] or s[f"{k}_change"] is None
                                                       else f"{s[f'{k}_change']:+.1%}"))] for s in more["steps"]])
        st = r["stability"]
        seeds = f"Simulation: {len(st['seeds'])} seeds of {st['n_trials']:,} years"
        if "var_spread" in st:
            seeds += f", {st['var_spread']:.1%} apart on the P99 and {st['tvar_spread']:.1%} on the TVaR"
        if st.get("against_exact"):
            a = st["against_exact"]
            seeds += "; against the exact figure " + ", ".join(
                f"{k} {v:+.1%}" for k, v in (("P99", a["var"]), ("TVaR", a["tvar"])) if v is not None)
        self.bounds_notes.setText(seeds + ".\n" + "\n".join(r["notes"] + ([more["note"]] if more else [])))

    def items(self, points: List[Dict[str, Any]]) -> List[Tuple[str, str, float]]:
        key = self.group.currentData()
        totals: Dict[str, float] = {}
        labels: Dict[str, str] = {}
        if key == "risk":
            return [(p["id"], p["name"], p["expected_annual_loss"]) for p in points]
        if key == "category":
            for p in points:
                c = p.get("category") or tr("(no category)")
                totals[c] = totals.get(c, 0.0) + p["expected_annual_loss"]
            return [(c, c, v) for c, v in totals.items()]
        units = {u.id: u for u in self.svc.list_business_units()}
        top = self.unit.currentData()
        children = [u.id for u in units.values() if u.parent_id == top or (top is None and u.parent_id not in units)]
        own = {p["business_unit_id"] for p in points}
        while len(children) == 1 and top not in own:  # a single unit at the top: show what is under it
            top = children[0]
            children = [u.id for u in units.values() if u.parent_id == top]
        if not children:
            return [(p["id"], p["name"], p["expected_annual_loss"]) for p in points]

        def branch(uid: Optional[str]) -> Optional[str]:
            """The child of the selected unit that uid is under (None: the selected unit itself)."""
            while uid is not None and uid not in children:
                if uid == top:
                    return None
                uid = units[uid].parent_id if uid in units else None
            return uid
        for p in points:
            b = branch(p["business_unit_id"])
            k = b or f"own:{top}"
            labels[k] = units[b].name if b else f"{units[top].name if top in units else ''} {tr('(own risks)')}"
            totals[k] = totals.get(k, 0.0) + p["expected_annual_loss"]
        return [(k, labels[k], v) for k, v in totals.items()]

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        residual, unit_id = self.after.isChecked(), self.unit.currentData()
        self.up.setEnabled(unit_id is not None)
        self.bounds.fill([])  # the figures were for other data or another selection: check again
        self.bounds_notes.setText("")
        self.stronger.hide()
        points = self.svc.heatmap(residual=residual, unit_id=unit_id)["points"]
        self.treemap.set_items(self.items(points))
        if not points:
            self.curve.set_curves(None)
            self.figures.fill([])
            return
        try:
            c = self.svc.total_curves(residual, unit_id)
        except Exception as e:
            self.curve.message = str(e)
            self.curve.set_curves(None)
            self.figures.fill([])
            return
        self.curve.set_curves(c, fits=True)
        ln, gm = c["lognormal"], c["gamma"]
        self.figures.fill([
            ["Expected annual loss", money(c["expected_annual_loss"]), money(c["expected_annual_loss"]),
             money(c["expected_annual_loss"])],
            ["Median (P50)", money(c["p50"]), money(ln.get("p50")), money(gm.get("p50"))],
            ["Value at Risk at 10% (P90)", money(c["var_10"]), money(ln.get("p90")), money(gm.get("p90"))],
            ["P99", "", money(ln.get("p99")), money(gm.get("p99"))],
            ["Conditional Value at Risk at 10%", money(c["cvar_10"]), "", ""],
        ])

    def clicked(self, item_id: str) -> None:
        index = self.unit.findData(item_id)  # an organisation: go down into it (risks have no index)
        if self.group.currentData() == "unit" and index >= 0:
            self.unit.setCurrentIndex(index)

    def go_up(self) -> None:
        uid = self.unit.currentData()
        if uid is None:
            return
        parent = self.svc.get_business_unit(uid).parent_id
        self.unit.setCurrentIndex(max(0, self.unit.findData(parent)))


# ---------------------------------------------------------------------------

MEASURE_NAMES = {"p99": "P99", "p80": "P80", "mean": "Expected annual loss"}


class SensitivityPage(Page):
    """
    Which estimates the total depends on most: every risk's frequency and loss per event moved down and
    up, one at a time, exactly; a tornado of the largest swings and whether an appetite then flips.
    """

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Sensitivity and uncertainty of the inputs"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.unit.currentIndexChanged.connect(self.clear)
        self.swing = QSpinBox()
        self.swing.setRange(5, 50)
        self.swing.setSingleStep(5)
        self.swing.setValue(20)
        self.swing.setPrefix("± ")
        self.swing.setSuffix(" %")
        self.swing.valueChanged.connect(self.clear)
        self.measure = QComboBox()
        for key, name in MEASURE_NAMES.items():
            self.measure.addItem(name, key)
        self.measure.currentIndexChanged.connect(self.show_result)
        self.go = QPushButton("Calculate")
        self.go.setProperty("primary", True)
        self.go.clicked.connect(self.calculate)
        for w in (self.unit, QLabel("Move each estimate"), self.swing, QLabel("and show"), self.measure, self.go):
            bar.addWidget(w)
        bar.addStretch(1)
        self.layout_.addLayout(bar)
        intro = QLabel("Each risk's frequency and its loss per event are moved down and up, one at a time, after "
                       "controls; the total is worked out again exactly, with the risks as independent. The "
                       "estimates at the top carry the result: check them first.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        split = QSplitter(Qt.Vertical)
        self.chart = TornadoChart("The largest swings (green: the estimate lower, red: higher)")
        split.addWidget(self.chart)
        self.table = Table(["Risk", "Input", "Lower", "Higher", "Swing", "Appetite"], numeric=[2, 3, 4])
        split.addWidget(self.table)
        split.setSizes([360, 300])
        self.layout_.addWidget(split, 1)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.layout_.addWidget(self.notes)
        self.result: Optional[Dict[str, Any]] = None

        ubar = QHBoxLayout()
        ulabel = QLabel("<b>The figures as ranges.</b> Each estimate is uncertain: by its source (data ×1.5, "
                        "structured judgement ×2, judgement ×3, set on each risk), by calibration with incidents, "
                        "or by the risk's own factor. Drawn many times, each draw exact.")
        ulabel.setWordWrap(True)
        ubar.addWidget(ulabel, 1)
        self.draws = QSpinBox()
        self.draws.setRange(20, 2000)
        self.draws.setSingleStep(50)
        self.draws.setValue(100)
        self.draws.setSuffix(" draws")
        self.draws.valueChanged.connect(self.clear_ranges)
        ubar.addWidget(self.draws)
        self.go_ranges = QPushButton("Calculate ranges")
        self.go_ranges.clicked.connect(self.calculate_ranges)
        ubar.addWidget(self.go_ranges)
        self.layout_.addLayout(ubar)
        self.ranges = Table(["", "Today", "Low (5%)", "Middle", "High (95%)"], numeric=[1, 2, 3, 4])
        self.ranges.setMaximumHeight(190)
        self.layout_.addWidget(self.ranges)
        self.range_notes = QLabel()
        self.range_notes.setWordWrap(True)
        self.layout_.addWidget(self.range_notes)

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        self.clear()
        self.clear_ranges()

    def clear_ranges(self) -> None:
        self.ranges.fill([])
        self.range_notes.setText("")

    def calculate_ranges(self) -> None:
        self.clear_ranges()
        self.background.start("Ranges from the inputs", functools.partial(
            self.svc.input_uncertainty, self.draws.value(), 42, self.unit.currentData()), self._ranged)

    def _ranged(self, work: Future) -> None:
        try:
            r = work.result()
        except PreparationStopped:
            return
        except (DomainError, ValueError, OSError) as e:
            show_error(self, e)
            return
        names = {"mean": "Expected annual loss", "p50": "Median (P50)", "p80": "P80", "p90": "P90", "p99": "P99",
                 "tvar99": "TVaR 99"}
        rows = [[names[k], money(v["today"]), money(v["p5"]), money(v["p50"]), money(v["p95"])]
                for k, v in r["figures"].items()]
        rows += [[f"Appetite '{a['name']}' breached", "yes" if a["breached_today"] else "no", "", "",
                  f"in {a['share_breached']:.0%} of the draws"] for a in r["appetite"]]
        self.ranges.fill(rows)
        self.range_notes.setText("\n".join(r["notes"]))

    def clear(self) -> None:
        """The figures were for other data, another unit or another swing: calculate again."""
        self.result = None
        self.chart.message = "Press Calculate"
        self.chart.set_rows([], 0)
        self.table.fill([])
        self.notes.setText("")

    def calculate(self) -> None:
        with busy():
            r = guarded(self, lambda: self.svc.input_sensitivity(self.swing.value() / 100, self.unit.currentData()))
        if r:
            self.result = r
            self.show_result()

    def show_result(self) -> None:
        r = self.result
        if not r:
            return
        key = self.measure.currentData()
        name = MEASURE_NAMES[key]
        rows = [x for x in r["inputs"] if x.get("scalable")]
        rows.sort(key=lambda x: abs(x[f"swing_{key}"]), reverse=True)
        self.chart.set_rows([(f"{x['risk']} ({tr(x['input'])})", x["low"][key], x["high"][key]) for x in rows[:12]],
                            r["base"][key], f"{name} of the total, base {money(r['base'][key])}")

        def appetite(x: Dict[str, Any]) -> str:
            flips = [lo["name"] for lo, hi in zip(x["low"]["appetite"], x["high"]["appetite"])
                     if lo["breached"] != hi["breached"]]
            return ("decides " + ", ".join(flips)) if flips else ""
        table = [[x["risk"], x["input"], money(x["low"][key]), money(x["high"][key]), money(x[f"swing_{key}"]),
                  appetite(x)] for x in rows]
        table += [[x["risk"], x["input"], "", "", "", "cannot be scaled"] for x in r["inputs"] if not x.get("scalable")]
        colors = {(i, 5): "#fecaca" for i, row in enumerate(table) if row[5].startswith("decides")}
        self.table.fill(table, colors=colors)
        said = any("left out here" in n for n in r["notes"])  # the dependence is named in a note already
        self.notes.setText("\n".join(r["notes"] + ([] if said else [r["note"]])))


# ---------------------------------------------------------------------------

ESTIMATE_NAMES = {"frequency": "How often", "loss": "Loss per event", "effect": "The control's effect"}


def estimate_value(what: str, value: Optional[float]) -> str:
    """An estimate as it is said: how often, an amount per event, or the share a control removes."""
    if value is None:
        return "–"
    return often(value) if what == "frequency" else f"{value:.0%}" if what == "effect" else money(value)


class InformationPage(Page):
    """Which estimate is worth improving, because it could change whether a planned control pays for itself."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Worth knowing"))
        intro = QLabel("Which estimate is worth improving before you decide on a planned control? One that could change "
                       "the choice. An estimate can be very uncertain and still worth nothing to improve, when the "
                       "choice is the same whatever it turns out to be.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Estimate", "What", "Today", "The choice turns at", "Half as uncertain, worth a year",
                            "Known exactly, worth a year", "Control it decides"], numeric=[4, 5])
        self.table.setToolTip("Half as uncertain: the most a study is worth a year when it halves the uncertainty of the "
                              "estimate. Known exactly: the most any study can be worth.")
        split.addWidget(self.table)
        self.decisions = Table(["Planned control", "Net a year at the estimates", "Net a year on average",
                                "Choice on average", "Chance it is wrong"], numeric=[1, 2, 4])
        self.decisions.setToolTip("On average: over all the values the estimates can have, by how uncertain they are.")
        split.addWidget(self.decisions)
        split.setSizes([360, 260])
        self.layout_.addWidget(split, 1)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        self.layout_.addWidget(self.notes)

    def refresh(self) -> None:
        r = guarded(self, self.svc.value_of_information)
        if not r:
            return
        rows = []
        for e in r["estimates"]:
            first = e["controls"][0]   # the choice it matters most to
            rows.append([e["name"], ESTIMATE_NAMES[e["what"]], estimate_value(e["what"], e["estimate"]),
                         estimate_value(e["what"], first["turns_at_value"]), money(e["worth_improving"]),
                         money(e["worth_knowing"]), first["name"] if e["worth_knowing"] >= 1 else ""])
        self.table.fill(rows)
        self.decisions.fill([[d["name"], money(d["net_at_estimates"]), money(d["net_on_average"]),
                              "Pays for itself" if d["choice"] == "FUND" else "Does not pay for itself",
                              f"{d['chance_wrong']:.0%}"] for d in r["decisions"]],
                            colors={(i, 4): "#fecaca" if d["chance_wrong"] >= 0.25 else "#bbf7d0"
                                    for i, d in enumerate(r["decisions"])})
        none = [] if r["decisions"] else ["There is no planned control with a cost and an effect to decide on."]
        self.notes.setText("\n".join(none + r["notes"] + [r["note"]]))


# ---------------------------------------------------------------------------

class ConsequencesPage(Page):
    """The scales of consequences that are not money, and what the risks would cost to avoid on them."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Non-monetary consequences"))
        bar = QHBoxLayout()
        self.scale = QComboBox()
        self.scale.currentIndexChanged.connect(self.show_scale)
        self.after = QCheckBox("After controls")
        self.after.setChecked(True)
        self.after.toggled.connect(self.refresh)
        bar.addWidget(QLabel("Scale"))
        bar.addWidget(self.scale)
        bar.addWidget(self.after)
        bar.addStretch(1)
        for text, slot in (("New scale", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        top = QHBoxLayout()
        self.levels = Table(["Description", "Level", "Amount to avoid it"], numeric=[1, 2])
        self.level_bars = BarChart("Amount to avoid a consequence, by level", "Level", "Amount", percent=False)
        top.addWidget(self.levels, 1)
        top.addWidget(self.level_bars, 1)
        self.layout_.addLayout(top, 1)
        bottom = QHBoxLayout()
        self.by_risk = Table(["Risk", "Scale", "Level", "Chance per event", "Events a year", "Expected a year"],
                             numeric=[2, 3, 4, 5])
        self.risk_bars = BarChart("Expected amount a year, by risk", "", "Amount a year", percent=False)
        bottom.addWidget(self.by_risk, 1)
        bottom.addWidget(self.risk_bars, 1)
        self.layout_.addLayout(bottom, 1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.layout_.addWidget(self.summary)
        self.views: Dict[str, Dict[str, Any]] = {}

    def refresh(self) -> None:
        current = self.scale.currentData()
        self.views = {s.id: self.svc.scale_view(s) for s in self.svc.list_consequence_scales()}
        self.scale.blockSignals(True)
        self.scale.clear()
        for sid, v in self.views.items():
            self.scale.addItem(v["name"], sid)
        self.scale.setCurrentIndex(max(0, self.scale.findData(current)))
        self.scale.blockSignals(False)
        self.show_scale()
        try:
            report = self.svc.non_monetary_report(residual=self.after.isChecked())
        except Exception as e:  # e.g. no risks yet
            self.by_risk.fill([])
            self.risk_bars.set_bars([], [])
            self.summary.setText(str(e))
            return
        rows, bars = [], []
        for r in report["by_risk"]:
            for c in r["consequences"]:
                rows.append([r["name"], c["scale"], c["level"], f"{c['probability']:.0%}",
                             f"{c['events_per_year']:.3g}", money(c["expected_annual"])])
            bars.append((r["name"], r["expected_annual"]))
        self.by_risk.fill(rows)
        bars = bars[:12]
        self.risk_bars.set_bars([n[:24] for n, _ in bars], [v for _, v in bars])
        text = f"Non-monetary, expected a year: {money(report['expected_annual'])}"
        if report.get("economic_expected_annual") is not None:
            text += (f"   Economic expected loss: {money(report['economic_expected_annual'])}"
                     f"   Total including both: {money(report['total_expected_annual'])}")
        self.summary.setText(text + "\n" + report["note"])

    def show_scale(self, *_: Any) -> None:
        v = self.views.get(self.scale.currentData())
        if not v:
            self.levels.fill([])
            self.level_bars.set_bars([], [])
            return
        self.levels.fill([[a["description"], a["level"], money(a["amount"])] for a in v["amounts"]])
        self.level_bars.set_bars([str(a["level"]) for a in v["amounts"]], [a["amount"] for a in v["amounts"]])

    def add(self) -> None:
        d = ScaleDialog(self.svc, parent=self)
        if d.exec():
            v = d.values()
            if guarded(self, lambda: self.svc.create_consequence_scale(**v)) is not None:
                self.changed()

    def edit(self) -> None:
        sid = self.scale.currentData()
        if not sid:
            return
        d = ScaleDialog(self.svc, self.svc.get_consequence_scale(sid), parent=self)
        if d.exec():
            with self.svc.context(reason=d.change_reason()):
                if guarded(self, lambda: self.svc.update_consequence_scale(sid, **d.values())) is not None:
                    self.changed()

    def delete(self) -> None:
        sid = self.scale.currentData()
        if sid and QMessageBox.question(self, "Delete", f"Delete the scale '{self.scale.currentText()}'?")                 == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_consequence_scale(sid) or True):
                self.changed()


for _name in ("add", "edit", "delete"):
    setattr(ConsequencesPage, _name, _editor_only(getattr(ConsequencesPage, _name)))


# ---------------------------------------------------------------------------

class OwnersPage(Page):
    """
    Who owns each risk, in the line and in each structure that places accountability: the risks
    with no owner (nothing may fall between two chairs) or with several. Double-click a risk to
    name its owner.
    """

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Owners"))
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.layout_.addWidget(self.status)
        self.summary = Table(["Structure", "Risks", "One owner", "Without owner", "Owned twice"], numeric=[1, 2, 3, 4])
        self.summary.setMaximumHeight(160)
        self.summary.itemSelectionChanged.connect(self.show_gaps)
        self.layout_.addWidget(self.summary)
        self.gaps = Table(["Risk", "Organisation", "Gap", "Owners found"])
        self.gaps.doubleClicked.connect(lambda *_: self.edit(self.gaps))
        self.layout_.addWidget(self.gaps, 1)
        hint = QLabel("Double-click a risk to name its owner. An owner in a structure is the owner of the risk's "
                      "place in it (or the place above), unless the risk names one of its own.")
        hint.setWordWrap(True)
        self.layout_.addWidget(hint)
        title = QLabel("May count twice")
        title.setObjectName("SectionTitle")
        self.layout_.addWidget(title)
        self.overlap_status = QLabel()
        self.overlap_status.setWordWrap(True)
        self.layout_.addWidget(self.overlap_status)
        self.overlap = Table(["Risk", "Organisation", "Its scenarios", "Why"])
        self.overlap.doubleClicked.connect(lambda *_: self.edit(self.overlap))
        self.layout_.addWidget(self.overlap, 1)
        self.overview: Dict[str, Any] = {"structures": []}

    def refresh(self) -> None:
        current = self.summary.selected_key()
        self.overview = self.svc.accountability_overview()
        rows = self.overview["structures"]
        self.summary.fill([[r["structure"], r["risks"], r["owned"], len(r["without_owner"]), len(r["owned_twice"])]
                           for r in rows], keys=[r["dimension_id"] or "line" for r in rows],
                          colors={(i, c): "#fecaca" for i, r in enumerate(rows)
                                  for c, n in ((3, r["without_owner"]), (4, r["owned_twice"])) if n})
        self.status.setText("Every risk has exactly one owner in every structure." if self.overview["complete"] else
                            "Some risks have no owner, or more than one, in a structure: select it to see them.")
        keys = [r["dimension_id"] or "line" for r in rows]
        self.summary.selectRow(keys.index(current) if current in keys else 0)
        self.show_gaps()
        self.show_overlap()

    def show_overlap(self) -> None:
        """Risks that may describe the same loss (their scenarios and the scenario overlap reference data)."""
        o = self.svc.scenario_overlap()
        rows: List[List[Any]] = []
        keys: List[str] = []

        def add(risks: List[Dict[str, Any]], why: str) -> None:
            for r in risks:
                rows.append([r["name"], r["business_unit"] or "?",
                             ", ".join(s["id"] + (f" {s['title']}" if s["title"] else "") for s in r["scenarios"]), why])
                keys.append(r["id"])

        for x in o["same_scenario"]:
            add(x["risks"], f"The same scenario {x['scenario']['id']}")
        for g in o["groups"]:
            keep = f"; keep {g['keep']}" if g["keep"] else "; which to keep is not decided"
            add(g["risks"], f"Group {g['group']}: {g['label'] or ''}{keep}")
        for r in o["unknown"]:
            add([r], "Scenario not in the reference data (a typing error?)")
        self.overlap.fill(rows, keys=keys)
        if rows:
            text = ("These risks may describe the same loss, and so count twice in the totals. Check them: nothing "
                    "is merged or left out. Double-click a risk to change its scenarios.")
        elif not o["linked_risks"]:
            text = ("No risk has scenarios yet. Give a risk the ids of the scenarios it describes (in the risk "
                    "dialog); with scenario overlap reference data this shows risks that may count twice.")
        elif not o["reference_data"]:
            text = (f"{o['linked_risks']} risks have scenarios, but there is no reference data with scenarios "
                    "to compare them with.")
        else:
            text = f"No two of the {o['linked_risks']} risks with scenarios seem to describe the same loss."
        self.overlap_status.setText(text)

    def show_gaps(self) -> None:
        key = self.summary.selected_key()
        row = next((r for r in self.overview["structures"] if (r["dimension_id"] or "line") == key), None)
        if row is None:
            self.gaps.fill([])
            return
        names = unit_names(self.svc)
        rows = [[r["name"], names.get(r["business_unit_id"], "?"), "No owner", ""] for r in row["without_owner"]]
        rows += [[r["name"], names.get(r["business_unit_id"], "?"), "Owned twice",
                  ", ".join(o["name"] or "?" for o in r["owners"])] for r in row["owned_twice"]]
        ids = [r["id"] for r in row["without_owner"]] + [r["id"] for r in row["owned_twice"]]
        self.gaps.fill(rows, keys=ids, colors={(i, 2): "#fecaca" for i in range(len(rows))})

    def edit(self, table: Optional[Table] = None) -> None:
        rid = (table or self.gaps).selected_key()
        if not rid:
            return
        from .dialogs import RiskDialog
        dialog = RiskDialog(self.svc, self.svc.get_risk(rid), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason() or "Owner named on the Owners page"):
                if guarded(self, lambda: self.svc.update_risk(rid, **dialog.values())) is not None:
                    self.changed()


OwnersPage.edit = _editor_only(OwnersPage.edit)  # type: ignore[method-assign]
