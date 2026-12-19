"""A simulated 180-day market for the testnet demo. Every number here is generated.

Three phases, with crypto and stocks sharing a common market factor:
  days   0-69   calm advance
  days  70-104  crypto crash (stocks fall less)
  days 105-179  recovery
120 warm-up days before day 0 give the stress index its history.

Also generates the GAIOS inputs: yields for 24 sovereign bond markets
(labelled Sovereign A..X, not real countries) and a prime rate. Spreads widen
during the crash.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List

import numpy as np

START = date(2026, 6, 22)
DAYS = 180
WARMUP = 120
ASSETS = {"BTC": 100_000.0, "ETH": 4_000.0, "SPY": 600.0, "QQQ": 520.0}
#            beta to market factor, own vol multiplier
CRYPTO = {"BTC": 1.0, "ETH": 1.25}
STOCKS = {"SPY": 1.0, "QQQ": 1.3}
PHASES = [  # (first day, crypto drift, crypto vol, stock drift, stock vol, spread widening bp/day)
    (-WARMUP, 0.0015, 0.022, 0.0004, 0.007, 0.0),
    (0, 0.0030, 0.024, 0.0007, 0.008, 0.0),
    (70, -0.0120, 0.052, -0.0025, 0.017, 1.6),
    (105, 0.0090, 0.030, 0.0025, 0.009, -0.8),
]
SOVEREIGNS = [f"Sovereign {chr(65 + i)}" for i in range(24)]


def phase(day: int):
    cur = PHASES[0]
    for p in PHASES:
        if day >= p[0]:
            cur = p
    return cur


@dataclass
class Scenario:
    dates: List[str]
    prices: Dict[str, List[float]]      # includes warm-up: index WARMUP is day 0
    yields: List[Dict[str, float]]      # day 0..DAYS-1
    prime: List[float]

    def px(self, sym: str, day: int) -> float:
        return self.prices[sym][WARMUP + day]

    def history(self, sym: str, day: int) -> List[float]:
        return self.prices[sym][: WARMUP + day + 1]

    def phase_name(self, day: int) -> str:
        return "calm advance" if day < 70 else "crypto crash" if day < 105 else "recovery"


def generate(seed: int = 2026) -> Scenario:
    rng = np.random.default_rng(seed)
    n = WARMUP + DAYS
    prices = {k: [v] for k, v in ASSETS.items()}
    for i in range(1, n):
        day = i - WARMUP
        _, cd, cv, sd, sv, _ = phase(day)
        crypto_f, stock_f = rng.normal(), rng.normal()
        common = rng.normal()
        for s, beta in CRYPTO.items():
            z = 0.6 * common + 0.5 * crypto_f + 0.62 * rng.normal()
            r = beta * cd + beta * cv * z
            prices[s].append(prices[s][-1] * float(np.exp(r)))
        for s, beta in STOCKS.items():
            z = 0.5 * common + 0.6 * stock_f + 0.62 * rng.normal()
            r = beta * sd + beta * sv * z
            prices[s].append(prices[s][-1] * float(np.exp(r)))
    # rescale so day 0 prices equal the reference prices
    for s, p in prices.items():
        k = ASSETS[s] / p[WARMUP]
        prices[s] = [round(x * k, 4) for x in p]

    base = {s: float(rng.uniform(0.025, 0.095)) for s in SOVEREIGNS}
    yields, prime, spread = [], [], 0.0
    for day in range(DAYS):
        spread = max(0.0, spread + phase(day)[5] / 10_000)
        for s in SOVEREIGNS:
            base[s] = float(np.clip(base[s] + rng.normal(0, 0.0004), 0.005, 0.2))
        yields.append({s: round(v + spread * (1 + 2 * (v > 0.06)), 6) for s, v in base.items()})
        prime.append(0.0725 if day < 90 else 0.07)   # one 25bp cut on day 90
    dates = [(START + timedelta(days=d)).isoformat() for d in range(DAYS)]
    return Scenario(dates, prices, yields, prime)
