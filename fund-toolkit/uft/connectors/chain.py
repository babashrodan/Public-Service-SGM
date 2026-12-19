"""On-chain side: deploy the fund contracts and anchor NAV attestations.

`pip install web3`. Env: UFT_RPC_URL (e.g. a Sepolia testnet RPC),
UFT_DEPLOYER_KEY (a testnet key, kept in .env). Compile the contracts with
`npm run build` in fund-toolkit/contracts (writes build/*.json).
"""
from __future__ import annotations

import json
import os
from typing import Any

from .base import env

BUILD = os.path.join(os.path.dirname(__file__), "..", "..", "contracts", "build")


def _web3():
    try:
        from web3 import Web3  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("pip install web3 for on-chain features") from e
    w3 = Web3(Web3.HTTPProvider(env("UFT_RPC_URL")))
    acct = w3.eth.account.from_key(env("UFT_DEPLOYER_KEY"))
    return w3, acct


def artifact(name: str) -> dict:
    with open(os.path.join(BUILD, f"{name}.json")) as f:
        return json.load(f)


def _send(w3, acct, tx: dict) -> Any:
    tx.setdefault("from", acct.address)
    tx.setdefault("nonce", w3.eth.get_transaction_count(acct.address))
    tx.setdefault("chainId", w3.eth.chain_id)
    signed = acct.sign_transaction(tx)
    h = w3.eth.send_raw_transaction(signed.raw_transaction)
    return w3.eth.wait_for_transaction_receipt(h)


def deploy(name: str, *args) -> str:
    w3, acct = _web3()
    a = artifact(name)
    c = w3.eth.contract(abi=a["abi"], bytecode=a["bytecode"])
    receipt = _send(w3, acct, c.constructor(*args).build_transaction({"from": acct.address}))
    return receipt.contractAddress


def anchor_nav(vault_address: str, nav_per_unit: float, merkle_root: str, decimals: int = 6) -> str:
    """Write a NAV attestation to FundVault.attestNav (manager-only)."""
    w3, acct = _web3()
    vault = w3.eth.contract(address=vault_address, abi=artifact("FundVault")["abi"])
    tx = vault.functions.attestNav(int(round(nav_per_unit * 10 ** decimals)),
                                   bytes.fromhex(merkle_root[2:])).build_transaction({"from": acct.address})
    return _send(w3, acct, tx).transactionHash.hex()
