"""GAIOS: Global Asset Interweb Network Operating System (infrastructure layer).

Two working pieces from the Gaios white paper in the research:

1. The Gaios Algorithmic Proof. "It will aggregate the rates of bonds in the
   market across all ... open share markets. After it aggregates ... it will
   average them out to a single base percentile that is adjusted on a rolling
   basis with market prime." `base_rate()` does exactly that: average the
   yields, blend toward the prime rate on a rolling window, and return the
   rate plus a Merkle root of the inputs. The root is posted to GaiosOracle so
   anyone can check which yields produced the rate. The lending pool prices
   credit off it and the fund uses it as its hurdle.

2. The monetary flows in the Gaios formula: Monetary input (Mi), Monetary
   output (Mo), Bridge 1 (M_inter) and Bridge 2 (M_outer). `FlowLedger` books
   every movement of the fund's money into one of the four, so the operating
   system can show where value enters, leaves, and crosses between rails.
   Mapping used here: Mi = money in (investor subscriptions, bond coupons
   and recoveries); Mo = investor money out;
   M_inter = transfers between the fund's own rails (on-chain wallet and
   brokerage); M_outer = value leaving to outside parties (fees, gas).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Sequence

import numpy as np

from .fund import merkle_root

FLOW_KINDS = ("Mi", "Mo", "M_inter", "M_outer")


@dataclass
class GaiosIndex:
    base_rate: float          # annual, decimal (rolling mean of `blended`)
    blended: float            # today's average blended toward prime
    raw_average: float
    prime: float
    markets: int
    inputs_root: str

    @property
    def base_rate_bps(self) -> int:
        return int(round(self.base_rate * 10_000))

    def as_dict(self) -> dict:
        return {**asdict(self), "base_rate_bps": self.base_rate_bps}


def base_rate(yields: Dict[str, float], prime: float, history: Sequence[float] = (),
              prime_weight: float = 0.25, window: int = 30) -> GaiosIndex:
    """Aggregate bond yields (decimals) into the GAIOS base rate."""
    if not yields:
        raise ValueError("no yields")
    avg = float(np.mean(list(yields.values())))
    blended = (1 - prime_weight) * avg + prime_weight * prime
    hist = list(history)[-(window - 1):] + [blended]
    rate = float(np.mean(hist))
    leaves = [f"{k}|{v:.6f}" for k, v in sorted(yields.items())] + [f"PRIME|{prime:.6f}"]
    return GaiosIndex(rate, blended, avg, prime, len(yields), merkle_root(leaves))


@dataclass
class Flow:
    day: int
    kind: str
    amount: float
    memo: str
    tx: str = ""


@dataclass
class FlowLedger:
    flows: List[Flow] = field(default_factory=list)

    def book(self, day: int, kind: str, amount: float, memo: str, tx: str = "") -> None:
        if kind not in FLOW_KINDS:
            raise ValueError(f"kind must be one of {FLOW_KINDS}")
        self.flows.append(Flow(day, kind, float(amount), memo, tx))

    def totals(self) -> Dict[str, float]:
        out = {k: 0.0 for k in FLOW_KINDS}
        for f in self.flows:
            out[f.kind] += f.amount
        return out

    def net_external(self) -> float:
        t = self.totals()
        return t["Mi"] - t["Mo"] - t["M_outer"]

    def as_list(self) -> List[dict]:
        return [asdict(f) for f in self.flows]
