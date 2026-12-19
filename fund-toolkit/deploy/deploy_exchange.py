"""Deploy the peer-to-peer exchange (registry, order book, credit market, bonds,
FX tokens) to an EVM network.

    python deploy/deploy_exchange.py --config deploy/exchange.example.json              # dry run: prints the plan
    python deploy/deploy_exchange.py --config deploy/exchange.example.json --execute \\
        --confirm-chain-id 84532                                                        # Base Sepolia, for example

Reads EXCHANGE_RPC_URL and EXCHANGE_DEPLOYER_KEY from fund-toolkit/.env. Writes
deployments/<chain_id>.json, which the `uft dex-*` commands read.

Safety: nothing is sent without --execute; --confirm-chain-id must match the RPC;
mainnets are refused unless --mainnet is also given. The contracts are not
audited. Running an exchange for bonds, loans or FX between members is
regulated in most places: get legal advice before inviting anyone onto it.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from uft import instruments as ins  # noqa: E402
from uft.cli import _load_dotenv  # noqa: E402
from uft.connectors.defi import sym32  # noqa: E402
from uft.connectors.exchange import deploy_bond, deploy_exchange, list_market  # noqa: E402
from uft.live import connect, network_name  # noqa: E402


def ts(s: str) -> int:
    return calendar.timegm(date.fromisoformat(s).timetuple())


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--rpc", default=None)
    ap.add_argument("--execute", action="store_true", help="actually send transactions")
    ap.add_argument("--confirm-chain-id", type=int, default=None)
    ap.add_argument("--mainnet", action="store_true", help="allow a mainnet (also needs --confirm-chain-id)")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "..", "deployments"))
    a = ap.parse_args(argv)
    _load_dotenv(os.path.join(HERE, "..", ".env"))
    cfg = json.load(open(a.config))

    c = connect(a.rpc, "EXCHANGE_DEPLOYER_KEY", allow_mainnet=a.mainnet, confirm_chain_id=a.confirm_chain_id)
    me = c.accounts[0]
    bal = c.w3.eth.get_balance(me) / 1e18
    who = lambda v: me if v == "deployer" else v
    plan = {"network": network_name(c.chain_id), "chain_id": c.chain_id, "deployer": me, "gas_balance": bal,
            "deploy": ["AccessRegistry", "PeerExchange", "CreditMarket"]
            + (["TestToken " + cfg["settlement"]["symbol"]] if cfg["settlement"].get("deploy") else [])
            + (["GaiosOracle"] if cfg["oracle"] == "deploy" else [])
            + [f"TestToken {f['symbol']}" for f in cfg.get("fx", []) if f.get("deploy")]
            + [f"BondToken {b['symbol']}" for b in cfg.get("bonds", [])],
            "markets": [f["symbol"] for f in cfg.get("fx", [])] + [b["symbol"] for b in cfg.get("bonds", [])],
            "kyc_members": len(cfg.get("members", [])), "taker_fee_bps": cfg.get("taker_fee_bps", 10)}
    if not a.execute:
        print(json.dumps({"dry_run": True, **plan, "next": f"rerun with --execute --confirm-chain-id {c.chain_id}"}, indent=2))
        return
    if a.confirm_chain_id != c.chain_id:
        raise SystemExit(f"refused: --execute needs --confirm-chain-id {c.chain_id}")

    start_block = c.block
    s = cfg["settlement"]
    settle = (c.deploy("TestToken", s["name"], s["symbol"], sender=me, label=s["symbol"]) if s.get("deploy")
              else c.w3.eth.contract(address=s["address"], abi=c._artifact("TestToken")["abi"]))
    oracle = (c.deploy("GaiosOracle", sender=me) if cfg["oracle"] == "deploy"
              else c.w3.eth.contract(address=cfg["oracle"], abi=c._artifact("GaiosOracle")["abi"]))
    st = deploy_exchange(c, me, settle, oracle, who(cfg.get("fee_to", "deployer")), cfg.get("taker_fee_bps", 10))
    reg, dex = st["registry"], st["dex"]
    c.tx(reg.functions.allow(me, 3, sym32("deployer")), me, "KYC approve deployer")
    for m in cfg.get("members", []):
        c.tx(reg.functions.allow(m, 1, b"\0" * 32), me, "KYC approve")
    out = {"chain_id": c.chain_id, "network": network_name(c.chain_id), "deployer": me, "start_block": start_block,
           "contracts": {"AccessRegistry": reg.address, "PeerExchange": dex.address, "CreditMarket": st["credit"].address,
                         "GaiosOracle": oracle.address, "Settlement": settle.address}, "fx": {}, "bonds": {}}
    for f in cfg.get("fx", []):
        t = (c.deploy("TestToken", f["name"], f["symbol"], sender=me, label=f["symbol"]) if f.get("deploy")
             else c.w3.eth.contract(address=f["address"], abi=c._artifact("TestToken")["abi"]))
        list_market(c, dex, me, t, settle, f["symbol"], tick=f["tick"], min_qty=f.get("min_qty", 0), min_tier=f.get("min_tier", 1))
        out["fx"][f["symbol"]] = t.address
    for b in cfg.get("bonds", []):
        terms = ins.BondTerms(b["symbol"], b["name"], b["issuer_name"], b["coupon"], b["freq"], ts(b["maturity"]),
                              ts(b["first_coupon"]), b.get("face", 100), b.get("rating", "NR"))
        if who(b["issuer"]) != me:
            raise SystemExit(f"{b['symbol']}: the issuer must deploy its own bond; set issuer to 'deployer' or run as the issuer")
        bond = deploy_bond(c, terms, settle, me, who(b["trustee"]), reg, b.get("min_tier", 1))
        list_market(c, dex, me, bond, settle, b["symbol"], tick=b.get("tick", 0.01), min_tier=b.get("min_tier", 1))
        out["bonds"][b["symbol"]] = bond.address
    out["txs"] = c.txlog
    os.makedirs(a.out_dir, exist_ok=True)
    path = os.path.join(a.out_dir, f"{c.chain_id}.json")
    with open(path, "w") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps({"deployed": path, **{k: out[k] for k in ("network", "contracts", "fx", "bonds")},
                      "transactions": len(c.txlog)}, indent=2))


if __name__ == "__main__":
    main()
