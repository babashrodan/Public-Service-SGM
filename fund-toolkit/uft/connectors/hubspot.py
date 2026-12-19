"""HubSpot CRM: investors are contacts, subscriptions are deals, statements are notes.

Env: HUBSPOT_ACCESS_TOKEN (a private-app token with crm.objects.contacts,
crm.objects.deals and crm.schemas.contacts scopes).

Each fund manager runs their fund out of their own HubSpot portal: LPs show
up with their units and current value as contact properties, every
subscription or redemption becomes a deal in a "Fund capital" pipeline, and
each NAV statement (with its on-chain Merkle root) is logged as a note.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import requests

from ..fund import Fund
from .base import env

API = "https://api.hubapi.com"
GROUP = "uft_fund"
PROPERTIES = [
    {"name": "uft_fund_name", "label": "Fund name", "type": "string", "fieldType": "text"},
    {"name": "uft_units", "label": "Fund units held", "type": "number", "fieldType": "number"},
    {"name": "uft_position_value", "label": "Fund position value", "type": "number", "fieldType": "number"},
    {"name": "uft_contributed", "label": "Capital contributed", "type": "number", "fieldType": "number"},
    {"name": "uft_wallet", "label": "Wallet address", "type": "string", "fieldType": "text"},
]


class DryRunSession:
    """Records every HubSpot request instead of sending it: an outbox you can
    review before connecting a real portal (and what the testnet demo uses)."""

    def __init__(self) -> None:
        self.headers: Dict[str, str] = {}
        self.outbox: List[dict] = []
        self._ids = 0

    def request(self, method: str, url: str, timeout: int = 30, json: dict | None = None, **kw):
        self.outbox.append({"method": method, "path": url.replace(API, ""), "body": json})
        if url.endswith("/search"):
            email = json["filterGroups"][0]["filters"][0]["value"]
            known = [o for o in self.outbox if o["method"] == "POST" and o["path"] == "/crm/v3/objects/contacts"
                     and o["body"]["properties"].get("email") == email and "id" in o]
            data = {"results": [{"id": known[0]["id"]}]} if known else {"results": []}
        else:
            self._ids += 1
            data = {"id": f"dry-{self._ids}"}
            self.outbox[-1]["id"] = data["id"]
        return _DryResponse(data)


class _DryResponse:
    status_code = 200
    content = b"{}"

    def __init__(self, data: dict) -> None:
        self._data = data

    def json(self) -> dict:
        return self._data

    def raise_for_status(self) -> None:
        return None


class HubSpotCRM:
    def __init__(self, session: requests.Session | None = None, token: str | None = None):
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token or env('HUBSPOT_ACCESS_TOKEN')}",
                               "Content-Type": "application/json"})

    def _req(self, method: str, path: str, **kw) -> dict:
        r = self.s.request(method, API + path, timeout=30, **kw)
        if r.status_code == 409:     # already exists
            return {"conflict": True}
        r.raise_for_status()
        return r.json() if r.content else {}

    # -------------------------------------------------------------- schema
    def ensure_properties(self) -> None:
        self._req("POST", "/crm/v3/properties/contacts/groups",
                  json={"name": GROUP, "label": "Fund (UFT)"})
        for p in PROPERTIES:
            self._req("POST", "/crm/v3/properties/contacts", json={**p, "groupName": GROUP})

    # ------------------------------------------------------------ contacts
    def find_contact(self, email: str) -> Optional[str]:
        res = self._req("POST", "/crm/v3/objects/contacts/search", json={
            "filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ", "value": email}]}],
            "properties": ["email"], "limit": 1})
        results = res.get("results", [])
        return results[0]["id"] if results else None

    def upsert_contact(self, email: str, properties: Dict[str, object]) -> str:
        props = {k: str(v) for k, v in properties.items()}
        cid = self.find_contact(email)
        if cid:
            self._req("PATCH", f"/crm/v3/objects/contacts/{cid}", json={"properties": props})
            return cid
        return self._req("POST", "/crm/v3/objects/contacts",
                         json={"properties": {"email": email, **props}})["id"]

    # --------------------------------------------------------------- deals
    def record_capital_event(self, contact_id: str, fund_name: str, kind: str, amount: float,
                             stage: str = "closedwon", pipeline: str = "default") -> str:
        deal = self._req("POST", "/crm/v3/objects/deals", json={"properties": {
            "dealname": f"{fund_name} - {kind} - {amount:,.2f}",
            "amount": str(amount if kind == "subscription" else -amount),
            "pipeline": pipeline, "dealstage": stage}})
        self._req("PUT", f"/crm/v4/objects/deals/{deal['id']}/associations/default/contacts/{contact_id}")
        return deal["id"]

    def log_note(self, contact_id: str, body: str, ts_iso: str) -> str:
        note = self._req("POST", "/crm/v3/objects/notes", json={
            "properties": {"hs_note_body": body, "hs_timestamp": ts_iso},
            "associations": [{"to": {"id": contact_id},
                              "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202}]}]})
        return note["id"]

    # ---------------------------------------------------------------- sync
    def sync_fund(self, fund: Fund, with_statement: bool = False) -> List[dict]:
        """Push every investor's units and value to HubSpot; optionally log a NAV statement."""
        att = fund.attestation() if with_statement else None
        out = []
        for inv in fund.investors.values():
            if not inv.email:
                continue
            props = {"firstname": inv.name, "uft_fund_name": fund.name, "uft_units": round(inv.units, 6),
                     "uft_position_value": round(fund.investor_value(inv.investor_id), 2),
                     "uft_contributed": round(inv.contributed, 2)}
            cid = self.upsert_contact(inv.email, props)
            inv.crm_contact_id = cid
            if att:
                body = (f"<b>{fund.name} statement</b><br>NAV per unit: {att['nav_per_unit']}<br>"
                        f"Your units: {inv.units:.6f}<br>Value: {props['uft_position_value']:,} {fund.base_currency}<br>"
                        f"Proof-of-fund root: {att['merkle_root']}")
                self.log_note(cid, body, att["ts"])
            out.append({"investor_id": inv.investor_id, "contact_id": cid})
        return out
