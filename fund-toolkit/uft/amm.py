"""Swap exchange from the research, corrected to a constant-product market maker.

The original priced swaps at the pool ratio (amount * b / a), so a large
trade could empty the pool at no price impact. With x * y = k, price moves
against large trades, and the pool can never be drained.
"""
from __future__ import annotations

from typing import Dict


class SwapExchange:
    def __init__(self, fee: float = 0.003) -> None:
        self.fee = fee
        self.liquidity_pools: Dict[str, dict] = {}

    @staticmethod
    def _key(a: str, b: str) -> str:
        return "_".join(sorted((a, b)))

    def add_liquidity(self, token_a: str, token_b: str, amount_a: float, amount_b: float) -> None:
        pool = self.liquidity_pools.setdefault(self._key(token_a, token_b), {token_a: 0.0, token_b: 0.0})
        pool[token_a] += amount_a
        pool[token_b] += amount_b

    def quote(self, token_in: str, token_out: str, amount_in: float) -> float:
        pool = self.liquidity_pools[self._key(token_in, token_out)]
        x, y = pool[token_in], pool[token_out]
        dx = amount_in * (1 - self.fee)
        return y * dx / (x + dx)

    def swap(self, token_in: str, token_out: str, amount_in: float) -> float:
        out = self.quote(token_in, token_out, amount_in)
        pool = self.liquidity_pools[self._key(token_in, token_out)]
        pool[token_in] += amount_in
        pool[token_out] -= out
        return out

    def price(self, token: str, quote: str) -> float:
        pool = self.liquidity_pools[self._key(token, quote)]
        return pool[quote] / pool[token]
