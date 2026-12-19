"""Connecting the exchange to a real network, with the safety gates in one place.

* Keys come from the environment (fund-toolkit/.env) and sign locally; they are
  never printed or sent anywhere.
* Every connection reports the chain id before anything is sent.
* Mainnets are refused unless the caller passes allow_mainnet=True, which the
  deploy script and CLI only do with an explicit --mainnet flag *and* a matching
  --confirm-chain-id. The contracts are unaudited: use public testnets first.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from .connectors.base import env
from .connectors.defi import Chain

MAINNETS = {1: "Ethereum", 10: "Optimism", 56: "BNB Chain", 100: "Gnosis", 137: "Polygon", 8453: "Base",
            42161: "Arbitrum One", 43114: "Avalanche C-Chain", 59144: "Linea", 534352: "Scroll"}
TESTNETS = {11155111: "Sepolia", 84532: "Base Sepolia", 421614: "Arbitrum Sepolia", 11155420: "OP Sepolia",
            80002: "Polygon Amoy", 31337: "local anvil"}


def network_name(chain_id: int) -> str:
    return MAINNETS.get(chain_id) or TESTNETS.get(chain_id) or f"chain {chain_id}"


def connect(rpc: Optional[str] = None, key_var: str = "EXCHANGE_TRADER_KEY", allow_mainnet: bool = False,
            confirm_chain_id: Optional[int] = None, extra_keys: Optional[list] = None) -> Chain:
    """extra_keys: more private keys to sign with (e.g. throwaway smoke-test wallets); accounts[0] is key_var's."""
    rpc = rpc or env("EXCHANGE_RPC_URL")
    key = os.environ.get(key_var, "")
    keys = ([key] if key else []) + list(extra_keys or [])
    chain = Chain(rpc, private_keys=keys or None)
    cid = chain.chain_id
    if cid in MAINNETS:
        if not allow_mainnet:
            raise SystemExit(f"refused: {MAINNETS[cid]} mainnet (chain {cid}). The exchange contracts are unaudited; "
                             f"use a public testnet. To override pass --mainnet --confirm-chain-id {cid}.")
        if confirm_chain_id != cid:
            raise SystemExit(f"refused: pass --confirm-chain-id {cid} to confirm you mean {MAINNETS[cid]} mainnet")
    elif confirm_chain_id is not None and confirm_chain_id != cid:
        raise SystemExit(f"refused: RPC is chain {cid} ({network_name(cid)}), not {confirm_chain_id}")
    if not key and cid != 31337:
        raise SystemExit(f"{key_var} is not set; add the wallet's private key to fund-toolkit/.env")
    return chain


def load_deployment(path: str, chain: Chain):
    """Contracts from a deployments/<chain>.json written by deploy/deploy_exchange.py."""
    with open(path) as f:
        d = json.load(f)
    if d["chain_id"] != chain.chain_id:
        raise SystemExit(f"{path} is for chain {d['chain_id']}, but the RPC is chain {chain.chain_id}")
    c = chain
    a = lambda name: c._artifact(name)["abi"]
    out = {"meta": d,
           "dex": c.w3.eth.contract(address=d["contracts"]["PeerExchange"], abi=a("PeerExchange")),
           "registry": c.w3.eth.contract(address=d["contracts"]["AccessRegistry"], abi=a("AccessRegistry")),
           "credit": c.w3.eth.contract(address=d["contracts"]["CreditMarket"], abi=a("CreditMarket"))}
    out["bonds"] = {s: c.w3.eth.contract(address=x, abi=a("BondToken")) for s, x in d.get("bonds", {}).items()}
    return out
