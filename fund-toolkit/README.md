# Universal Fund Toolkit (UFT)

Open tooling for anyone to set up a fund, take in capital from members,
invest it across crypto and stock markets, and keep investors informed,
with Claude Code as the operations desk.

It is built from the code and models in *Quantum Time Sequencing for the
Creation of Financial Modules using Rotational Kinematics and Objective
Logistic Mapping* (J. B. Samuel): the HADES code base (`Portfolio`,
`BankAccount`, `RiskTool`, `InvestmentRegistry`, `SwapExchange`, ccxt
trading), the SGM Equity 2-and-20 fund structure, the Orion Algorithm, the
logistic-map financial sequences, `rotate_3d`, and the Treasury, Custody,
DAO and Proof-of-Stake contracts.

## What is new here

| Idea | Where | What it does |
|---|---|---|
| **Portfolio as a rotating body** | `uft/kinematics.py` | Weights map to the unit sphere (v = sqrt(w)). Drift is an angle; rebalancing is a rotation along the great circle, capped per run so the fund never lurches. Every intermediate step is a valid portfolio. |
| **Logistic-map regime engine** | `uft/chaos.py` | Fits r to any price series via quadratic-map conjugacy (scale-free: same answer in cents or BTC), confirms with the Lyapunov exponent, and turns the regime into an exposure multiplier. |
| **Orion LIFO scoring** | `uft/orion.py` | The nine variables, Systemic first. A failed plumbing check rejects the asset outright; passing scores tilt target weights. |
| **Proof of Fund** | `Fund.attestation()`, `FundVault.attestNav` | Each NAV statement carries a Merkle root of holdings that is anchored on-chain, so any investor can verify the numbers they were sent. |
| **Members-only on-chain units** | `contracts/FundVault.sol` | ERC-20 fund units that only allowlisted members can hold or transfer. |
| **Quorum treasury** | `contracts/FundTreasury.sol` | No single key moves on-chain assets; approvers vote on specific proposals. |
| **Guardrails first** | `uft/guardrails.py` | Paper by default, no leverage by default, 25% position cap, human approval for every live order, kill switch. |

## Architecture

```
            Claude Code  (CLAUDE.md rules + /fund-* slash commands)
                 |
            uft CLI (JSON in/out)
                 |
   +-------------+--------------+-------------------+
   | Fund ledger | Research     | Engine            |
   | units, NAV, | chaos.py     | effective target  |
   | 2/20 + HWM, | orion.py     | -> great-circle   |
   | attestation | kinematics   |    step -> orders |
   +-------------+--------------+---------+---------+
                                          |
                                guardrails.check()
                                          |
     +-----------+-----------+------------+-----------+-------------+
     | Paper     | ccxt      | Alpaca     | Plaid     | HubSpot     | web3
     | broker    | crypto    | stocks/ETF | bank      | CRM         | FundVault
     +-----------+-----------+------------+-----------+-------------+
```

## Quick start (paper money, no keys needed)

```bash
cd fund-toolkit
pip install -e ".[dev]"
```

```bash
uft init "Harbor Digital Fund"
```

```bash
uft investor lp1 "Ada Lee" --email ada@example.com
```

```bash
uft subscribe lp1 50000
```

```bash
uft target BTC:crypto=0.20 ETH:crypto=0.15 SPY:equity=0.25 QQQ:equity=0.15
```

```bash
uft plan BTC=100000 ETH=4000 SPY=600 QQQ=520
```

A fresh all-cash fund sits far from its target (60 degrees here), and the
default cap of 0.08 rad per run would take 14 runs to get there. For the
first deployment, allow the full rotation in one go:

```bash
uft rebalance BTC=100000 ETH=4000 SPY=600 QQQ=520 --max-step 1.6
```

```bash
uft status
```

Or open Claude Code in this repository and use `/fund-status`,
`/fund-onboard`, `/fund-research` and `/fund-rebalance`.

## Connecting real accounts

Copy `.env.example` to `.env` and fill in what you use.

- **HubSpot:** create a private app with contacts, deals and contact-schema
  scopes. Run `uft crm-setup` once (adds a "Fund (UFT)" property group), then
  `uft crm-sync --statement` after each NAV update. Investors appear as
  contacts with units and value; each statement is logged as a note with its
  proof-of-fund root.
- **Bank (Plaid):** `uft bank` reads balances so you can reconcile fund
  cash. Money movement stays manual on purpose.
- **Stocks (Alpaca):** paper account by default. Leverage is whatever
  your Alpaca margin allows, further capped by `max_leverage` in
  `policy.json` (default 1.0, no borrowing).
- **Crypto (ccxt):** any ccxt exchange; sandbox mode unless `UFT_SANDBOX=0`.
- **On-chain:** `cd contracts && npm install && npm run build`, then deploy
  `FundVault` with `uft.connectors.chain.deploy("FundVault", name, symbol)` on a
  testnet first, and `uft anchor <vault-address>` after each `attest`.

Going live means: `uft policy live_trading=true`, keys in `.env`, and an
explicit `--approve` on each rebalance a person has reviewed.

## Tests

```bash
python -m pytest -q
```

## What changed from the research code

- The Solidity in the research targets 0.5 and does not compile (it loops
  over mappings and counts call results as votes). The contracts here are
  rewritten for 0.8.24 and compile cleanly; they have **not** been audited.
- `SwapExchange` priced at the pool ratio, so a large trade could drain a
  pool; it is now constant-product (x * y = k) with a fee.
- The Markowitz notebook cell stopped with a `Series.cov()` error; it is
  replaced with a working long-only minimum-variance optimizer.
- `liquidity()` divided volume by (supply − price); it now divides by the
  relative bid-ask spread.

## Important

This is research software, not investment advice. Contracts are unaudited.
Running a fund with other people's money can require registration or an
exemption (for example investment-adviser rules, Reg D, money-transmitter
licences for crypto) depending on where you and your investors are. Check
with counsel before taking outside capital, and start on paper.
