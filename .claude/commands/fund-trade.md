---
description: Trade on the peer-to-peer exchange (bonds, FX) after showing the order and getting approval
argument-hint: SYMBOL buy|sell QTY PRICE [--ioc]
---
From `fund-toolkit/` (needs EXCHANGE_RPC_URL, EXCHANGE_TRADER_KEY and a deployments/<chain>.json):

1. Run `python -m uft.cli dex-markets` and `python -m uft.cli dex-book <SYMBOL>`.
   Tell the manager which network this is (testnet or mainnet), the best bid
   and ask, and where their price sits against them.
2. Run `python -m uft.cli dex-order $ARGUMENTS` without `--approve`. It returns a
   preview, or a refusal (live trading off, kill switch, order too large).
   Explain the refusal; never change policy.json to get around it.
3. Show the order (side, quantity, price, notional, resting or immediate-or-cancel)
   and ask for approval of exactly this order. Stop and wait.
4. Only after a yes: rerun with `--approve`. Report the fills (price, quantity,
   counterparty), anything left resting with its order id, and the transaction.
5. For a resting order the manager wants gone: `dex-cancel <id> --approve`, again
   only after they ask.

On a bond's coupon date, `bond-claim <SYMBOL> --approve` collects the coupon.
Follow fund-toolkit/CLAUDE.md.
