---
description: Plan a regime-aware rebalance, show it, and execute only after approval
argument-hint: SYMBOL=PRICE ... [--venue paper|alpaca|kraken] [--regime-csv SYMBOL=file.csv]
---
From `fund-toolkit/`:

1. Run `python -m uft.cli plan $ARGUMENTS`.
2. Show the manager: current vs target weights, drift in degrees, steps remaining,
   each order (side, qty, notional) and every guardrail reason. If regimes were
   computed, say which assets were scaled down and why.
3. Ask for approval of exactly these orders. Stop and wait.
4. Only after a yes: run the same arguments with `rebalance` instead of `plan`.
   Add `--approve` only for a live venue and only because the manager approved.
5. Report fills, new NAV and remaining drift, then run `attest`.

Follow fund-toolkit/CLAUDE.md.
