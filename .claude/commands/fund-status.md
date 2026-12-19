---
description: Report the fund's NAV, holdings, drift from target and investor positions
---
From `fund-toolkit/`, run `python -m uft.cli status` (add `--dir $ARGUMENTS` if a fund directory was given).

Report, in plain words:
- NAV, NAV per unit vs the high-water mark, cash, leverage
- Holdings by asset class and the largest positions
- Each investor's units and current value
- How far the fund sits from its targets (run `plan` with the last marked prices if targets are set; do not execute)

Follow fund-toolkit/CLAUDE.md.
