---
description: Add an investor, book their subscription and sync them to HubSpot
argument-hint: <id> "<name>" <email> <amount>
---
From `fund-toolkit/`, with arguments $ARGUMENTS:

1. Confirm with the manager that the money has actually arrived in the fund's
   bank account (check with `python -m uft.cli bank` if Plaid is set up).
2. `python -m uft.cli investor <id> "<name>" --email <email>`
3. `python -m uft.cli subscribe <id> <amount>` and report the units issued and unit price.
4. If HUBSPOT_ACCESS_TOKEN is set: `python -m uft.cli crm-sync --statement`.
5. If the fund has an on-chain FundVault, remind the manager to allowlist the
   investor's wallet and issue matching units.

Follow fund-toolkit/CLAUDE.md.
