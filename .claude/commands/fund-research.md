---
description: Run the research signals (logistic-map regime, Orion score) on an asset
argument-hint: <SYMBOL> <prices.csv> ['<orion scores json>']
---
From `fund-toolkit/`, with $ARGUMENTS:

1. `python -m uft.cli regime <prices.csv>`: report r, the Lyapunov exponent, the
   regime and the exposure multiplier it implies.
2. If Orion scores were given, `python -m uft.cli orion '<json>'`: report the
   composite, pass/fail, and which variables drove it (Systemic first).
3. If neither CSV nor scores exist yet, help the manager build them: for a
   crypto asset, fetch daily closes with ccxt (`CcxtBroker.get_ohlcv`) into a
   CSV with a `close` column; for Orion, walk through the nine questions in
   `uft/orion.py` and agree a 0-100 score for each.

These are research signals, not recommendations. Follow fund-toolkit/CLAUDE.md.
