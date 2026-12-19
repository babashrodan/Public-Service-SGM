"""Logistic-map regime engine ("objective Logistic Mapping" in the research).

The research generates financial sequences with x[n+1] = r*x*(1-x) + shipping_cost
across r = 2.5, 3.2, 3.5, 3.8. Here that idea runs the other way: we *fit* r to
a real price series, then read the market's regime from where r sits on the
bifurcation diagram, and confirm it with the Lyapunov exponent
(positive = chaotic: small changes now lead to very different outcomes).

The regime sets how much risk the fund is allowed to carry.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Sequence

import numpy as np

R_PERIOD_DOUBLING = 3.0
R_PERIOD_FOUR = 1 + 6 ** 0.5          # ~3.449
R_ONSET_OF_CHAOS = 3.5699456


def logistic_map(r: float, x0: float, num_steps: int, friction: float = 0.0) -> List[float]:
    """The research's `logistic_map_with_shipping`; friction = shipping/transaction cost."""
    xs = [x0]
    for _ in range(num_steps - 1):
        x = xs[-1]
        xs.append(r * x * (1 - x) + friction)
    return xs


def lyapunov_exponent(r: float, x0: float = 0.5, n: int = 2000, burn: int = 200) -> float:
    x, total = x0, 0.0
    for i in range(n + burn):
        x = r * x * (1 - x)
        if i >= burn:
            total += np.log(max(abs(r * (1 - 2 * x)), 1e-12))
    return total / n


def normalize(series: Sequence[float]) -> np.ndarray:
    """Squeeze a price window into (0, 1) so the logistic map can describe it."""
    a = np.asarray(series, dtype=float)
    lo, hi = a.min(), a.max()
    if hi - lo < 1e-12:
        return np.full_like(a, 0.5)
    return 0.05 + 0.9 * (a - lo) / (hi - lo)


def fit_r(prices: Sequence[float]) -> float:
    """Fit r without caring about price scale.

    Regress the general quadratic map x[t+1] = a + b*x[t] + c*x[t]^2, then use
    the fact that every quadratic map is conjugate to z -> z^2 + C with
    C = a*c + b/2 - b^2/4, and the logistic map with parameter r has
    C = r/2 - r^2/4. Solving gives r = 1 + sqrt(1 - 4C). Because the fit is
    affine-invariant, it reads the same regime from prices in cents or in BTC.
    """
    x = normalize(prices)
    X = np.column_stack([np.ones(len(x) - 1), x[:-1], x[:-1] ** 2])
    (a, b, c), *_ = np.linalg.lstsq(X, x[1:], rcond=None)
    C = a * c + b / 2 - b * b / 4
    disc = 1 - 4 * C
    if disc < 0:
        return 4.0
    return float(np.clip(1 + np.sqrt(disc), 0.0, 4.0))


@dataclass
class Regime:
    r: float
    lyapunov: float
    name: str
    exposure: float  # multiplier on risk-asset targets, 0..1

    def as_dict(self) -> dict:
        return {"r": round(self.r, 4), "lyapunov": round(self.lyapunov, 4),
                "regime": self.name, "exposure": self.exposure}


REGIME_TABLE = [
    (R_PERIOD_DOUBLING, "stable", 1.00),
    (R_PERIOD_FOUR, "cyclical", 0.85),
    (R_ONSET_OF_CHAOS, "bifurcating", 0.65),
    (4.01, "chaotic", 0.40),
]


def classify(r: float) -> Regime:
    lam = lyapunov_exponent(r) if r > 0 else -np.inf
    for limit, name, exposure in REGIME_TABLE:
        if r < limit:
            break
    # A chaotic r with a negative exponent sits in a periodic window: treat as bifurcating.
    if name == "chaotic" and lam < 0:
        name, exposure = "bifurcating", 0.65
    return Regime(r, float(lam), name, exposure)


def regime_of(prices: Iterable[float], window: int = 60) -> Regime:
    p = list(prices)[-window:]
    if len(p) < 10:
        raise ValueError("need at least 10 prices")
    return classify(fit_r(p))


def bifurcation(r_min: float = 2.5, r_max: float = 4.0, steps: int = 300, keep: int = 60,
                burn: int = 300) -> List[tuple]:
    """Points (r, x) for drawing the bifurcation diagram."""
    pts = []
    for r in np.linspace(r_min, r_max, steps):
        x = 0.5
        for _ in range(burn):
            x = r * x * (1 - x)
        for _ in range(keep):
            x = r * x * (1 - x)
            pts.append((float(r), float(x)))
    return pts


# ---------------------------------------------------------------------------
# Market stress -> r. Fitting r to raw prices reads almost every real market as
# "stable" (trending and crashing series alike give r between about 1 and 2.6:
# the fit measures mean reversion, not stress). So for live use the toolkit maps
# an objective stress reading onto r and reads the regime off the bifurcation
# diagram: r = 2.5 + 1.5 * stress, stress in [0, 1].
# ---------------------------------------------------------------------------
def stress_index(prices: Sequence[float], vol_window: int = 20, lookback: int = 120,
                 dd_window: int = 60, dd_full: float = 0.30) -> float:
    """0 = calm, 1 = maximum stress.

    Half is the percentile rank of today's realized volatility among the
    trailing `lookback` days of rolling volatility (scale-free), half is the
    drawdown from the `dd_window`-day high, scaled so `dd_full` counts as full.
    """
    p = np.asarray(prices, dtype=float)
    if len(p) < vol_window + 2:
        return 0.5
    r = np.diff(np.log(p))
    vols = np.array([r[max(0, i - vol_window):i].std() for i in range(vol_window, len(r) + 1)])
    hist = vols[-lookback:]
    vol_rank = float((hist <= hist[-1]).mean())
    peak = p[-dd_window:].max()
    dd = (peak - p[-1]) / peak
    return float(np.clip(0.5 * vol_rank + 0.5 * min(dd / dd_full, 1.0), 0.0, 1.0))


def market_regime(prices: Sequence[float], **kw) -> Regime:
    """The regime the fund trades on: stress mapped onto the logistic map's r."""
    return classify(2.5 + 1.5 * stress_index(prices, **kw))
