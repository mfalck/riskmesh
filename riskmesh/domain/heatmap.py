"""
A quantitative heat map: each risk plotted by how often its events happen (expected events a
year, x) and what one event costs (y), both on log scales.

On log scales, the risks with the same expected annual loss (events a year x mean loss per
event) lie on a straight diagonal line, so the map has the lines of equal expected annual loss
at whole decades (10k, 100k, 1M a year, ...). Two risks in the same cell of a 1-5 matrix can be
a hundred times apart here, and the diagonals show which one costs more.

The tail version puts each risk's contribution to the total's TVaR on the y axis instead (exact
for independent risks, see euler.py; else from a Monte Carlo simulation with standard errors, see
`risk_model.tail_contributions`): the risks that make the bad years are at the top, whether they
are frequent or rare.

The figures are the residual ones (after controls) by default, like the rest of RiskMesh. The
loss per event is the risk's whole loss of one event, incl. consequences of an outage.
"""
import html
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from .consequences import Severity
from .risk_model import annual_event_probability, expected_annual_loss, typical_event_loss

ONE_EVENT_A_YEAR = {"type": "poisson", "rate": 1.0}


def _events_per_year(freq: Dict[str, Any]) -> float:
    return float(freq["p"]) if freq["type"] == "bernoulli" else float(freq["rate"])


def risk_point(risk: Dict[str, Any], residual: bool = True) -> Dict[str, Any]:
    """The figures of one risk (an engine risk dict) on the map."""
    freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
    sev = Severity.from_risk(risk, residual)
    severity = sev if sev.has_consequences else sev.impact
    events = _events_per_year(freq)
    mean = expected_annual_loss(ONE_EVENT_A_YEAR, severity)  # the mean loss of one event
    return {
        "events_per_year": events,
        "annual_probability": annual_event_probability(freq),
        "typical_event_loss": typical_event_loss(severity),
        "mean_event_loss": mean,
        "expected_annual_loss": expected_annual_loss(freq, severity),
    }


def _decades(values: List[float]) -> Tuple[float, float]:
    """Whole decades around the values (at least one decade wide)."""
    lo = 10.0 ** math.floor(math.log10(min(values)))
    hi = 10.0 ** math.ceil(math.log10(max(values)))
    if hi <= lo:
        hi = lo * 10
    return lo, hi


def _usable(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def iso_lines(x_range: Tuple[float, float], y_range: Tuple[float, float]) -> List[Dict[str, Any]]:
    """
    The lines of equal x * y at whole decades that cross the box, each as the segment inside it:
    {"value", "from": [x, y], "to": [x, y]}.
    """
    (x0, x1), (y0, y1) = x_range, y_range
    out = []
    for k in range(math.floor(math.log10(x0 * y0)), math.ceil(math.log10(x1 * y1)) + 1):
        value = 10.0 ** k
        start, end = max(x0, value / y1), min(x1, value / y0)
        if end > start * (1 + 1e-9):
            out.append({"value": value, "from": [start, value / start], "to": [end, value / end]})
    return out


def build(risks: Dict[str, Dict[str, Any]], residual: bool = True,
          tail: Optional[Dict[str, Any]] = None,
          unit_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    The heat map of the risks (engine risk dicts by id): a point per risk, the axes' ranges in
    whole decades, and the lines of equal expected annual loss inside them.

    `tail` = {"level", "tvar", "contributions": {risk id: contribution}, optionally "std_errors"} adds
    each risk's TVaR contribution (and its standard error, if simulated) and the ranges of the tail version (x = events a year, y = contribution).
    A risk with no events or no loss cannot be placed on a log scale: it is a point with
    `on_map` false.
    """
    unit_names = unit_names or {}
    points = []
    for rid, r in risks.items():
        p = {"id": rid, "name": r.get("name"), "category": r.get("category") or None,
             "business_unit_id": r.get("business_unit_id"),
             "business_unit": unit_names.get(r.get("business_unit_id") or ""), **risk_point(r, residual)}
        p["on_map"] = _usable(p["events_per_year"]) and _usable(p["typical_event_loss"])
        if tail is not None:
            p["tail_contribution"] = float(tail["contributions"].get(rid, 0.0))
            se = (tail.get("std_errors") or {}).get(rid)
            p["tail_std_error"] = float(se) if se is not None else None  # None: exact (or not simulated)
            p["on_tail_map"] = _usable(p["events_per_year"]) and _usable(p["tail_contribution"])
        points.append(p)
    points.sort(key=lambda p: p["expected_annual_loss"], reverse=True)
    out: Dict[str, Any] = {"residual": residual, "points": points, "x_range": None, "y_range": None,
                           "iso_lines": []}
    shown = [p for p in points if p["on_map"]]
    if shown:
        out["x_range"] = _decades([p["events_per_year"] for p in shown])
        out["y_range"] = _decades([p["typical_event_loss"] for p in shown]
                                  + [p["mean_event_loss"] for p in shown if _usable(p["mean_event_loss"])])
        out["iso_lines"] = iso_lines(out["x_range"], out["y_range"])
    if tail is not None:
        on_tail = [p for p in points if p["on_tail_map"]]
        out["tail"] = {**{k: v for k, v in tail.items() if k not in ("contributions", "std_errors")},
                       "x_range": _decades([p["events_per_year"] for p in on_tail]) if on_tail else None,
                       "y_range": _decades([p["tail_contribution"] for p in on_tail]) if on_tail else None}
    return out


# -- SVG ---------------------------------------------------------------------------------------------

_NOT_XML = re.compile("[^\u0009\u000a\u000d -퟿-�]")
COLOURS = ("#2a6fdb", "#d9822b", "#2e9e5b", "#c2416b", "#7b5cc4", "#8a6d3b", "#1d9aa8", "#6b7280")


def _text(value: Any, limit: int = 60) -> str:
    """User text for the SVG: characters XML cannot hold removed, cut short, and escaped."""
    s = _NOT_XML.sub("", str(value if value is not None else ""))
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return html.escape(s, quote=True)


def short_amount(value: float) -> str:
    """1500 -> 1.5k, 2e6 -> 2M, 0.05 -> 0.05."""
    for size, suffix in ((1e12, "T"), (1e9, "bn"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= size:
            return f"{value / size:.3g}{suffix}"
    return f"{value:.3g}"


def to_svg(result: Dict[str, Any], tail: bool = False, title: Optional[str] = None) -> str:
    """
    The map as a self-contained SVG: log axes in whole decades, a dot per risk coloured by
    category, and (for the ordinary map) the dashed lines of equal expected annual loss.
    With `tail`, y is each risk's TVaR contribution instead of its typical loss per event.
    """
    width, height = 860, 600
    left, right, top, bottom = 80, 200, 50, 60
    plot_w, plot_h = width - left - right, height - top - bottom
    if tail:
        t = result.get("tail") or {}
        x_range, y_range = t.get("x_range"), t.get("y_range")
        points = [p for p in result["points"] if p.get("on_tail_map")]
        y_of = "tail_contribution"
        level = t.get("level")
        y_label = f"Contribution to TVaR {level:g} a year" if isinstance(level, (int, float)) else "TVaR contribution"
    else:
        x_range, y_range = result.get("x_range"), result.get("y_range")
        points = [p for p in result["points"] if p.get("on_map")]
        y_of = "typical_event_loss"
        y_label = "Loss per event (median)"
    when = "after controls" if result.get("residual", True) else "before controls"
    heading = title or ("Quantitative heat map, tail" if tail else "Quantitative heat map") + f" ({when})"
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" font-family="sans-serif" font-size="11">',
             f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
             f'<text x="{left}" y="28" font-size="15" font-weight="bold">{_text(heading, 120)}</text>']
    if not points or not x_range or not y_range:
        parts.append(f'<text x="{left}" y="{top + 30}">No risk has both events and a loss to show.</text></svg>')
        return "\n".join(parts)

    lx0, lx1 = math.log10(x_range[0]), math.log10(x_range[1])
    ly0, ly1 = math.log10(y_range[0]), math.log10(y_range[1])

    def sx(x: float) -> float:
        return left + (math.log10(x) - lx0) / (lx1 - lx0) * plot_w

    def sy(y: float) -> float:
        return top + plot_h - (math.log10(y) - ly0) / (ly1 - ly0) * plot_h

    parts.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="#fafafa" stroke="#999"/>')
    for k in range(round(lx0), round(lx1) + 1):
        x = sx(10.0 ** k)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" stroke="#e3e3e3"/>')
        parts.append(f'<text x="{x:.1f}" y="{top + plot_h + 16}" text-anchor="middle">{short_amount(10.0 ** k)}</text>')
    for k in range(round(ly0), round(ly1) + 1):
        y = sy(10.0 ** k)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#e3e3e3"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{short_amount(10.0 ** k)}</text>')
    parts.append(f'<text x="{left + plot_w / 2}" y="{height - 18}" text-anchor="middle">'
                 'Expected events a year</text>')
    parts.append(f'<text transform="translate(18 {top + plot_h / 2}) rotate(-90)" text-anchor="middle">'
                 f'{_text(y_label)}</text>')
    if not tail:
        for line in result.get("iso_lines", []):
            (ax, ay), (bx, by) = line["from"], line["to"]
            parts.append(f'<line x1="{sx(ax):.1f}" y1="{sy(ay):.1f}" x2="{sx(bx):.1f}" y2="{sy(by):.1f}" '
                         'stroke="#b0b0b0" stroke-dasharray="5 4"/>')
            parts.append(f'<text x="{sx(bx) - 4:.1f}" y="{sy(by) - 4:.1f}" text-anchor="end" fill="#888">'
                         f'{short_amount(line["value"])} a year</text>')
    categories = sorted({p["category"] or "" for p in points})
    colour = {c: COLOURS[i % len(COLOURS)] for i, c in enumerate(categories)}
    for p in points:
        x, y = sx(p["events_per_year"]), sy(p[y_of])
        tip = (f'{p["name"]}: {short_amount(p["events_per_year"])} events a year, '
               f'{short_amount(p["typical_event_loss"])} per event (median), '
               f'{short_amount(p["expected_annual_loss"])} expected a year')
        parts.append(f'<g><title>{_text(tip, 300)}</title>'
                     f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{colour[p["category"] or ""]}" '
                     'fill-opacity="0.85" stroke="#333" stroke-width="0.5"/>'
                     f'<text x="{x + 7:.1f}" y="{y + 4:.1f}">{_text(p["name"], 30)}</text></g>')
    lx = left + plot_w + 16
    parts.append(f'<text x="{lx}" y="{top + 4}" font-weight="bold">Category</text>')
    for i, c in enumerate(categories):
        y = top + 22 + i * 18
        parts.append(f'<circle cx="{lx + 5}" cy="{y - 4}" r="5" fill="{colour[c]}"/>'
                     f'<text x="{lx + 16}" y="{y}">{_text(c or "(no category)", 26)}</text>')
    left_out = len(result["points"]) - len(points)
    if left_out:
        parts.append(f'<text x="{left}" y="{height - 4}" fill="#888">{left_out} risk(s) without events or loss '
                     'are not shown.</text>')
    parts.append("</svg>")
    return "\n".join(parts)
