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
| **GAIOS rate oracle** | `uft/gaios.py`, `contracts/GaiosOracle.sol` | Aggregates bond yields into one base rate that prices DeFi credit and sets the fund hurdle; books every flow as Mi, Mo, M_inter or M_outer. |
| **On-chain execution router** | `uft/connectors/defi.py` | Routes each order to an AMM swap, liquidity position, lending supply, or brokerage with on-chain cash settlement, then reconciles. |
| **Peer-to-peer exchange** | `contracts/PeerExchange.sol`, `uft/connectors/exchange.py` | A non-custodial on-chain order book: members trade bonds and FX directly with each other, wallet to wallet, price-time priority, KYC-gated by `AccessRegistry.sol`. |
| **Tokenized bonds and member credit** | `contracts/BondToken.sol`, `contracts/CreditMarket.sol`, `uft/instruments.py` | Bonds that pay coupons to whoever holds them, with trustee-declared default and recovery; secured loans between members that can be repaid, liquidated or sold to another member. Yields and loan rates are priced off the GAIOS rate. |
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

## Run the whole system on a local testnet

The demo starts an anvil chain and deploys the fund (FundVault, FundTreasury),
the DeFi venues (OSD, WBTC, WETH, two AMM pools, a lending pool), the GAIOS
oracle and the peer-to-peer exchange (access registry, order book, credit
market, four bonds, three FX tokens). Then it plays 180 simulated days: a calm
advance, a crypto crash and a recovery. The fund takes in three investors,
rebalances weekly through the AMM, liquidity, lending, the exchange and a
brokerage that settles on-chain, collects its bond coupons, pays fees through
the 2-of-3 treasury, attests NAV on-chain weekly, sends statements to a HubSpot
dry-run outbox and reconciles its ledger to the chain. On the exchange, six
members trade with each other, a bond dealer and an FX market maker; issuers
pay coupons; one high-yield issuer defaults and pays a recovery; a bill matures;
and members lend to each other against collateral.

```bash
curl -L https://foundry.paradigm.xyz | bash && foundryup
```

```bash
pip install -e ".[dev]" web3 && (cd contracts && npm install && npm run build)
```

```bash
python demo/run_testnet.py
```

```bash
python -m http.server -d ../dashboard 8000
```

Open http://localhost:8000 for the fund command center (overview, portfolio
and DeFi, models, trades and guardrails, exchange, on-chain, investors and
CRM, GAIOS, research lab). The run is deterministic: the same seed gives the
same chain. It takes about three minutes.

In the included run (simulated market): the fund returned −0.3% against −8.6%
for a 60% SPY / 40% BTC benchmark, with a worst drawdown of −17.6% against
−41.3%, and every weekly reconciliation matched. The cost of that caution
showed in the calm phase, where the fund trailed (106.5 vs 117.5 at day 60).
The exchange saw 627 trades, 418 of them directly between members. The fund
never held the bond that defaulted, but only because its illustrative Orion
scores put that issuer under the pass mark: the default itself is scripted.

## Peer-to-peer exchange on a public network

The same contracts deploy to any EVM chain. Keys stay in `.env` and sign
locally; every step says which network it is on before sending.

```bash
python deploy/deploy_exchange.py --config deploy/exchange.example.json
```

That is a dry run: it prints the network, the deployer wallet and what would be
deployed. To deploy (Base Sepolia shown; use your testnet's chain id):

```bash
python deploy/deploy_exchange.py --config deploy/exchange.example.json --execute --confirm-chain-id 84532
```

It writes `deployments/<chain_id>.json`.

### Testnet runbook (Base Sepolia, from your own computer)

1. Make a wallet for testnet use only (for example `cast wallet new` from
   Foundry) and get Base Sepolia ETH for it from a faucet. Never reuse a wallet
   that holds real funds.
2. In `fund-toolkit/.env`: `EXCHANGE_RPC_URL` (a Base Sepolia RPC, public or
   from a provider) and `EXCHANGE_DEPLOYER_KEY` (that wallet's key).
3. Dry run, read the output, then deploy (the example config is 12
   transactions, about 8.7M gas):

```bash
python deploy/deploy_exchange.py --config deploy/exchange.example.json
```

```bash
python deploy/deploy_exchange.py --config deploy/exchange.example.json --execute --confirm-chain-id 84532
```

4. Smoke test: two throwaway member wallets (keys kept in memory for the run,
   funded with a little gas by the deployer) cross an order, buy a short-dated
   bond, collect a coupon and take and repay a loan. Writes
   `deployments/84532.smoke.json` with every transaction hash.

```bash
python deploy/smoke_test.py --confirm-chain-id 84532
```

5. Start the price keeper. It posts ECB reference FX rates (api.frankfurter.app)
   and the GAIOS rate. Put the bond yields you want aggregated into
   `deploy/keeper.example.json` first: the ones there are samples. Prices that
   jump more than 15% are held back unless you pass `--force`.

```bash
python deploy/keeper.py --confirm-chain-id 84532 --interval 3600
```

6. Watch it: the snapshot reads the chain into `dashboard/data/testnet.json`
   for `dashboard/testnet.html` (links go to Basescan).

```bash
python deploy/snapshot.py --every 60
```

7. Add your team: the compliance officer approves each wallet on
   `AccessRegistry` (tier 1 retail, 2 professional, 3 institution), mints them
   test dollars, and they trade with `/fund-trade` or the CLI.

Then, from Claude Code (`/fund-trade`) or the shell:

```bash
python -m uft.cli dex-book EURx
```

```bash
python -m uft.cli dex-order EURx buy 1000 1.08 --approve
```

Orders are refused unless `policy.json` has `live_trading: true`, the order is
within `max_order_notional`, and `--approve` is given. Mainnets are refused
unless you also pass `--mainnet --confirm-chain-id N`. To use real tokens
instead of test ones (a USD stablecoin as settlement, EURC for euros), put their
addresses in the config; amounts follow each token's own decimals.

Before real members or real money: the contracts need an independent audit,
and an exchange where members trade bonds, loans or FX with each other is a
regulated activity in most places (securities exchange or ATS rules, lending
and FX rules). `AccessRegistry` is where a KYC provider's decisions go, but the
legal structure has to come first.

### Regime calibration

Fitting r directly to price levels reads almost every real market as stable
(r between about 1 and 2.6 for trending and crashing series alike: the fit
measures mean reversion, not stress). For trading, `chaos.market_regime` maps
an objective stress reading (volatility percentile plus drawdown) onto
r = 2.5 + 1.5 × stress and reads the regime and Lyapunov exponent from the
logistic map. `fit_r` stays available as a structure diagnostic.

## GAIOS layer

`uft/gaios.py` and `contracts/GaiosOracle.sol` implement two parts of the
Gaios white paper: the Algorithmic Proof (bond yields across markets averaged
into one base rate, blended with prime on a rolling window, posted on-chain
with a Merkle root of its inputs) and the monetary flows Mi, Mo, M_inter and
M_outer. The lending pool prices credit off the GAIOS rate and the fund uses it
as its performance-fee hurdle. Consensus (aFBA), zero-knowledge proofs and the
mesh storage layer described in the paper are not built.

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

39 tests; the on-chain tests (router, exchange, bonds, credit, deploy script and CLI) run when `anvil` is on PATH (or `ANVIL` points to it).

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
