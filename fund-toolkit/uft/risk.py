"""Risk tools: the research's RiskTool, Sharpe ratio, liquidity and a working
Markowitz optimizer (the notebook version stopped at
`TypeError: Series.cov() missing 1 required positional argument`).
"""
from __future__ import annotations

from typing import Dict, Sequence

import numpy as np


class RiskTool:
    @staticmethod
    def calculate_covariance(asset1_returns, asset2_returns) -> float:
        return float(np.cov(asset1_returns, asset2_returns)[0, 1])

    @staticmethod
    def calculate_variance(returns) -> float:
        return float(np.var(returns))


def returns(prices: Sequence[float]) -> np.ndarray:
    p = np.asarray(prices, dtype=float)
    return p[1:] / p[:-1] - 1


def sharpe(rets: Sequence[float], risk_free: float = 0.0, periods: int = 365) -> float:
    r = np.asarray(rets, dtype=float) - risk_free / periods
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(periods)) if sd > 0 else 0.0


def max_drawdown(prices: Sequence[float]) -> float:
    p = np.asarray(prices, dtype=float)
    peak = np.maximum.accumulate(p)
    return float(((p - peak) / peak).min())


def value_at_risk(rets: Sequence[float], level: float = 0.95) -> float:
    """Historical one-period VaR as a positive loss fraction."""
    return float(-np.quantile(np.asarray(rets, dtype=float), 1 - level))


def liquidity(volume_24h: float, bid: float, ask: float) -> float:
    """Volume divided by relative spread (the research divided by supply minus price)."""
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid if mid > 0 else np.inf
    return float(volume_24h / spread) if spread > 0 else float("inf")


def markowitz(return_matrix: np.ndarray, symbols: Sequence[str], target_return: float | None = None,
              long_only: bool = True, iters: int = 4000) -> Dict[str, float]:
    """Minimum-variance weights (optionally hitting a target mean return).

    return_matrix: rows = periods, columns = assets.
    Uses projected gradient descent on the simplex, so it needs only numpy.
    """
    R = np.asarray(return_matrix, dtype=float)
    mu, cov = R.mean(axis=0), np.cov(R, rowvar=False)
    n = len(symbols)
    w = np.full(n, 1.0 / n)
    penalty = 0.0
    if target_return is not None:
        penalty = 100.0 * np.linalg.norm(cov, 2) / (float(mu @ mu) + 1e-18)
    step = 1.0 / (2 * (np.linalg.norm(cov, 2) + penalty * float(mu @ mu)) + 1e-18)
    for _ in range(iters):
        grad = 2 * cov @ w
        if target_return is not None:
            grad = grad + 2 * penalty * (w @ mu - target_return) * mu
        w = w - step * grad
        w = _project_simplex(w) if long_only else w / w.sum()
    return {s: float(x) for s, x in zip(symbols, w)}


def _project_simplex(v: np.ndarray) -> np.ndarray:
    u = np.sort(v)[::-1]
    css = np.cumsum(u)
    rho = np.nonzero(u * np.arange(1, len(v) + 1) > (css - 1))[0][-1]
    theta = (css[rho] - 1) / (rho + 1.0)
    return np.maximum(v - theta, 0)
