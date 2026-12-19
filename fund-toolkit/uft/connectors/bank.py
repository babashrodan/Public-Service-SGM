"""Bank accounts through Plaid (read balances, reconcile fund cash).

Env: PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ACCESS_TOKEN, PLAID_ENV (sandbox|production).
Moving money (ACH) is deliberately *not* automated: the toolkit records a
transfer request and a person sends it from the bank or Plaid Transfer.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List

import requests

from .base import env

HOSTS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}


@dataclass
class BankBalance:
    account_id: str
    name: str
    mask: str
    current: float
    available: float | None
    currency: str


@dataclass
class TransferRequest:
    direction: str        # "deposit" (bank -> fund) | "withdrawal" (fund -> bank)
    amount: float
    account_id: str
    memo: str
    status: str = "awaiting_human"


class PlaidBank:
    def __init__(self, session: requests.Session | None = None):
        self.host = HOSTS[os.environ.get("PLAID_ENV", "sandbox")]
        self.s = session or requests.Session()
        self.creds = {"client_id": env("PLAID_CLIENT_ID"), "secret": env("PLAID_SECRET")}
        self.access_token = env("PLAID_ACCESS_TOKEN")

    def balances(self) -> List[BankBalance]:
        r = self.s.post(f"{self.host}/accounts/balance/get", timeout=30,
                        json={**self.creds, "access_token": self.access_token})
        r.raise_for_status()
        out = []
        for a in r.json()["accounts"]:
            b = a["balances"]
            out.append(BankBalance(a["account_id"], a.get("name", ""), a.get("mask", ""),
                                   float(b.get("current") or 0), b.get("available"),
                                   b.get("iso_currency_code") or "USD"))
        return out

    @staticmethod
    def request_transfer(direction: str, amount: float, account_id: str, memo: str) -> TransferRequest:
        if direction not in ("deposit", "withdrawal") or amount <= 0:
            raise ValueError("bad transfer request")
        return TransferRequest(direction, amount, account_id, memo)
