"""Price keeper: posts FX and collateral prices and the GAIOS base rate to the
deployed GaiosOracle, so loan collateral checks and the dashboard use fresh data.

    python deploy/keeper.py --confirm-chain-id 84532 --once          # one round
    python deploy/keeper.py --confirm-chain-id 84532 --interval 3600 # every hour

Config: deploy/keeper.example.json. Sources:
  * "frankfurter": reference FX rates (ECB) from api.frankfurter.dev, free, no key.
    A token mapped to EUR is priced at USD per EUR, since the settlement token
    stands for dollars.
  * "file": prices from a local JSON file {"EURx": 1.08, ...}, for offline use
    or for collateral such as WETH that the FX source does not cover.
GAIOS: the bond yields and prime rate in the config's "gaios" block go through
uft.gaios.base_rate (with the rolling history kept in a state file) and are
posted with the Merkle root of the inputs.

Safety: a price more than --max-move (default 15%) away from the last posted one
is not sent unless --force; mainnets need --mainnet like every other tool here.
Signs with EXCHANGE_DEPLOYER_KEY (the oracle reporter).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from uft import gaios  # noqa: E402
from uft.cli import _load_dotenv  # noqa: E402
from uft.connectors.defi import sym32  # noqa: E402
from uft.live import connect, network_name  # noqa: E402


def frankfurter(currencies) -> dict:
    url = "https://api.frankfurter.dev/v1/latest?from=USD&to=" + ",".join(sorted(set(currencies)))
    with urllib.request.urlopen(url, timeout=15) as r:
        rates = json.load(r)["rates"]          # units of currency per 1 USD
    return {k: 1.0 / v for k, v in rates.items()}   # USD per unit


def gather(cfg: dict, base_dir: str) -> dict:
    prices = {}
    fx = cfg.get("fx", {})                       # token symbol -> ISO currency
    if fx:
        if cfg.get("fx_source", "frankfurter") == "frankfurter":
            usd = frankfurter(fx.values())
            prices.update({tok: usd[ccy] for tok, ccy in fx.items()})
        else:
            raise SystemExit(f"unknown fx_source {cfg['fx_source']}")
    if cfg.get("price_file"):
        path = cfg["price_file"] if os.path.isabs(cfg["price_file"]) else os.path.join(base_dir, cfg["price_file"])
        with open(path) as f:
            prices.update({k: float(v) for k, v in json.load(f).items()})
    return prices


def round_once(c, oracle, me, cfg, state, base_dir, max_move, force) -> dict:
    prices = gather(cfg, base_dir)
    sent, held = {}, {}
    for sym, px in prices.items():
        last = oracle.functions.price(sym32(sym)).call() / 1e18
        if last and abs(px / last - 1) > max_move and not force:
            held[sym] = {"new": px, "last": last, "move": px / last - 1}
        else:
            sent[sym] = px
    if sent:
        c.tx(oracle.functions.postPrices([sym32(s) for s in sent], [int(round(p * 1e18)) for p in sent.values()]),
             me, "post prices")
    out = {"posted": sent, "held_back": held}
    g = cfg.get("gaios")
    if g:
        idx = gaios.base_rate(g["yields"], g["prime"], state.get("gaios_history", []), window=g.get("window", 30))
        state.setdefault("gaios_history", []).append(idx.blended)
        state["gaios_history"] = state["gaios_history"][-365:]
        c.tx(oracle.functions.postIndex(idx.base_rate_bps, idx.markets, bytes.fromhex(idx.inputs_root[2:])), me, "post GAIOS index")
        out["gaios"] = {"base_rate": idx.base_rate, "markets": idx.markets, "inputs_root": idx.inputs_root}
    out["txs"] = [t["hash"] for t in c.txlog[-2:]] if (sent or g) else []
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "keeper.example.json"))
    ap.add_argument("--deployment", default=None)
    ap.add_argument("--rpc", default=None)
    ap.add_argument("--confirm-chain-id", type=int, required=True)
    ap.add_argument("--mainnet", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=3600)
    ap.add_argument("--max-move", type=float, default=0.15)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    _load_dotenv(os.path.join(HERE, "..", ".env"))
    cfg = json.load(open(a.config))
    c = connect(a.rpc, "EXCHANGE_DEPLOYER_KEY", allow_mainnet=a.mainnet, confirm_chain_id=a.confirm_chain_id)
    me = c.accounts[0]
    dpath = a.deployment or os.path.join(HERE, "..", "deployments", f"{c.chain_id}.json")
    meta = json.load(open(dpath))
    oracle = c.w3.eth.contract(address=meta["contracts"]["GaiosOracle"], abi=c._artifact("GaiosOracle")["abi"])
    if oracle.functions.reporter().call() != me:
        raise SystemExit(f"{me} is not the oracle's reporter; run the keeper with the deployer key")
    spath = os.path.join(os.path.dirname(dpath), f"{c.chain_id}.keeper-state.json")
    state = json.load(open(spath)) if os.path.exists(spath) else {}
    base_dir = os.path.dirname(os.path.abspath(a.config))
    print(f"keeper on {network_name(c.chain_id)} (chain {c.chain_id}), reporter {me}")
    while True:
        try:
            res = round_once(c, oracle, me, cfg, state, base_dir, a.max_move, a.force)
            with open(spath, "w") as f:
                json.dump(state, f)
            print(json.dumps({"at": int(time.time()), **res}))
        except Exception as e:  # keep running; a missed round is better than a crash loop
            print(json.dumps({"at": int(time.time()), "error": str(e)[:300]}))
            if a.once:
                raise
        if a.once:
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
