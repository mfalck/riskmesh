"""
How concentrated a total is: does it come from a few risks (categories, units) or from many?

From each part's share s_i of the total (s_i >= 0, adding up to 1):

* the Herfindahl-Hirschman index HHI = sum of s_i^2: 1/n when n parts are equal, 1 when one part
  is everything;
* the effective number of parts 1 / HHI: as many equal parts would be as concentrated;
* the largest share, the share of the three largest, and how few parts make half of the total.

Applied to the contributions to TVaR (who causes the bad years) and to the expected losses.
Parts of 0 are not counted, nor negative amounts (possible in a simulated contribution).
"""

from typing import Any, Dict, Iterable, Optional


def measure(values: Iterable[float]) -> Optional[Dict[str, Any]]:
    """The concentration of the amounts; None when there is nothing (a total of 0)."""
    amounts = sorted((a for a in (float(v) for v in values) if a > 0), reverse=True)
    total = sum(amounts)
    if total <= 0:
        return None
    shares = [a / total for a in amounts]
    hhi = sum(s * s for s in shares)
    cumulative, half = 0.0, len(shares)
    for k, s in enumerate(shares, start=1):
        cumulative += s
        if cumulative >= 0.5 - 1e-12:
            half = k
            break
    return {"count": len(shares), "hhi": hhi, "effective_number": 1.0 / hhi, "largest_share": shares[0],
            "top3_share": sum(shares[:3]), "half_count": half}
