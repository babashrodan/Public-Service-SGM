"""The Orion Algorithm: nine variables, read last-in-first-out.

From the research: "Six variables of the algorithm focus on the economic
stability of the economy itself and three are focused on the companies...
From the LIFO method, the last variable is pulled first." So Systemic is
checked first ("Is the plumbing good?") and carries the most weight, Currency
last and least.

Here it scores any investable thing (a token, a stock, a country market) on
0-100 per variable. A failed Systemic check stops the evaluation outright.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

VARIABLES = ["currency", "inflation", "banking", "dividend", "credit",
             "earnings_per_share", "financial", "cashflow", "systemic"]
LIFO_ORDER = list(reversed(VARIABLES))                    # systemic ... currency
WEIGHTS = {v: (9 - i) / 45 for i, v in enumerate(LIFO_ORDER)}  # 9/45 ... 1/45, sums to 1

QUESTIONS = {
    "systemic": "Can this market's plumbing carry the liquidity we add without seizing up?",
    "cashflow": "Has cash flow been missed more than once, and where is money moving?",
    "financial": "Can it maintain credit and liquidity?",
    "earnings_per_share": "Are earnings strong and consistent enough for emerging conditions?",
    "credit": "Is borrowing healthy, and who lends to whom?",
    "dividend": "Does it reliably return value to holders?",
    "banking": "Do local banking networks move money well at scale?",
    "inflation": "Is inflation eroding value in the home currency?",
    "currency": "How stable is the currency the asset is priced in?",
}


@dataclass
class OrionResult:
    composite: float
    passed: bool
    order: List[str]
    contributions: Dict[str, float] = field(default_factory=dict)
    stopped_at: str | None = None

    def as_dict(self) -> dict:
        return {"composite": round(self.composite, 2), "passed": self.passed,
                "stopped_at": self.stopped_at, "order": self.order,
                "contributions": {k: round(v, 2) for k, v in self.contributions.items()}}


def score(scores: Dict[str, float], systemic_floor: float = 40.0, pass_mark: float = 60.0) -> OrionResult:
    missing = [v for v in VARIABLES if v not in scores]
    if missing:
        raise ValueError(f"missing scores: {missing}")
    contributions, composite = {}, 0.0
    for v in LIFO_ORDER:
        s = float(scores[v])
        if not 0 <= s <= 100:
            raise ValueError(f"{v} must be 0-100")
        if v == "systemic" and s < systemic_floor:
            return OrionResult(0.0, False, LIFO_ORDER, {"systemic": 0.0}, stopped_at="systemic")
        contributions[v] = s * WEIGHTS[v]
        composite += contributions[v]
    return OrionResult(composite, composite >= pass_mark, LIFO_ORDER, contributions)


def tilt_targets(targets: Dict[str, float], results: Dict[str, OrionResult],
                 strength: float = 0.5) -> Dict[str, float]:
    """Lean target weights toward higher Orion scores; failing assets go to zero."""
    raw = {}
    for k, w in targets.items():
        r = results.get(k)
        if r is None:
            raw[k] = w
        elif not r.passed:
            raw[k] = 0.0
        else:
            raw[k] = w * (1 - strength + strength * r.composite / 100 * 2)
    total = sum(raw.values())
    return {k: v / total for k, v in raw.items()} if total > 0 else raw
