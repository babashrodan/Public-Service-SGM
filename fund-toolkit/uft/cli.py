"""`uft` command line. Claude Code runs these commands to manage a fund.

State lives in a fund directory (default ./my-fund): fund.json + policy.json.
Every command prints JSON so Claude (or any script) can read the result.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Dict, List

from . import chaos, orion
from .connectors.base import PaperBroker
from .engine import execute, plan
from .fund import Fund
from .guardrails import Policy


def _load_dotenv(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def _kv(pairs: List[str]) -> Dict[str, str]:
    out = {}
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"expected KEY=VALUE, got {p!r}")
        k, v = p.split("=", 1)
        out[k] = v
    return out


def _paths(d: str):
    return os.path.join(d, "fund.json"), os.path.join(d, "policy.json")


def _open(d: str):
    fp, pp = _paths(d)
    if not os.path.exists(fp):
        raise SystemExit(f"no fund at {d}; run `uft init` first")
    return Fund.load(fp), (Policy.load(pp) if os.path.exists(pp) else Policy())


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _status(f: Fund) -> dict:
    return {"fund": f.name, "nav": round(f.nav, 2), "nav_per_unit": round(f.nav_per_unit, 4),
            "cash": round(f.cash, 2), "borrowed": round(f.borrowed, 2), "leverage": round(f.leverage, 3),
            "high_water_mark": round(f.high_water_mark, 4), "fees_paid": round(f.fees_paid, 2),
            "weights": {k: round(v, 4) for k, v in f.weights().items()},
            "by_asset_class": {k: round(v, 4) for k, v in f.weights("asset_class").items()},
            "positions": {s: {"qty": p.qty, "price": p.last_price, "value": round(p.value, 2),
                              "class": p.asset_class, "venue": p.venue} for s, p in f.positions.items()},
            "investors": {i.investor_id: {"name": i.name, "units": round(i.units, 6),
                                          "value": round(f.investor_value(i.investor_id), 2),
                                          "contributed": i.contributed} for i in f.investors.values()},
            "targets": f.targets}


def _read_prices(path: str, column: str) -> List[float]:
    with open(path) as fh:
        return [float(r[column]) for r in csv.DictReader(fh) if r.get(column)]


def _broker(venue: str, prices: Dict[str, float]):
    if venue == "paper":
        return PaperBroker(prices)
    if venue == "alpaca":
        from .connectors.equities import AlpacaBroker
        return AlpacaBroker()
    from .connectors.crypto import CcxtBroker
    return CcxtBroker(venue, sandbox=os.environ.get("UFT_SANDBOX", "1") != "0")


def main(argv: List[str] | None = None) -> None:
    _load_dotenv()
    ap = argparse.ArgumentParser(prog="uft", description="Universal Fund Toolkit")
    ap.add_argument("--dir", default=os.environ.get("UFT_FUND_DIR", "my-fund"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init"); p.add_argument("name"); p.add_argument("--currency", default="USD")
    p.add_argument("--mgmt", type=float, default=0.02); p.add_argument("--perf", type=float, default=0.20)
    p.add_argument("--hurdle", type=float, default=0.0)

    p = sub.add_parser("investor"); p.add_argument("id"); p.add_argument("name"); p.add_argument("--email", default="")
    p = sub.add_parser("subscribe"); p.add_argument("id"); p.add_argument("amount", type=float)
    p = sub.add_parser("redeem"); p.add_argument("id"); p.add_argument("units", type=float)
    p = sub.add_parser("target", help="SYMBOL[:class]=weight ... (weights incl. CASH sum to 1)")
    p.add_argument("pairs", nargs="+")
    p = sub.add_parser("mark"); p.add_argument("pairs", nargs="+")
    sub.add_parser("status")
    p = sub.add_parser("regime"); p.add_argument("csv"); p.add_argument("--column", default="close")
    p.add_argument("--window", type=int, default=60)
    p = sub.add_parser("orion"); p.add_argument("scores", help="JSON of the nine 0-100 scores")
    for name in ("plan", "rebalance"):
        p = sub.add_parser(name); p.add_argument("prices", nargs="+", help="SYMBOL=PRICE")
        p.add_argument("--venue", default="paper"); p.add_argument("--max-step", type=float, default=0.08)
        p.add_argument("--regime-csv", nargs="*", default=[], help="SYMBOL=path.csv for regime scaling")
        if name == "rebalance":
            p.add_argument("--approve", action="store_true", help="human approved live orders")
    p = sub.add_parser("fees"); p.add_argument("--days", type=float, default=30)
    p.add_argument("--crystallize", action="store_true")
    p = sub.add_parser("borrow"); p.add_argument("amount", type=float)
    p = sub.add_parser("repay"); p.add_argument("amount", type=float)
    sub.add_parser("attest")
    p = sub.add_parser("anchor"); p.add_argument("vault")
    p = sub.add_parser("crm-sync"); p.add_argument("--statement", action="store_true")
    sub.add_parser("crm-setup")
    sub.add_parser("bank")
    p = sub.add_parser("policy"); p.add_argument("pairs", nargs="*", help="field=value to change")

    a = ap.parse_args(argv)
    fp, pp = _paths(a.dir)

    if a.cmd == "init":
        os.makedirs(a.dir, exist_ok=True)
        if os.path.exists(fp):
            raise SystemExit(f"{fp} exists")
        f = Fund(a.name, a.currency, a.mgmt, a.perf, a.hurdle)
        f.save(fp); Policy().save(pp)
        return _print({"created": fp, "policy": pp, **_status(f)})

    if a.cmd == "regime":
        return _print(chaos.regime_of(_read_prices(a.csv, a.column), a.window).as_dict())
    if a.cmd == "orion":
        return _print(orion.score(json.loads(a.scores)).as_dict())

    f, pol = _open(a.dir)
    save = True
    if a.cmd == "investor":
        f.add_investor(a.id, a.name, a.email); out = _status(f)["investors"][a.id]
    elif a.cmd == "subscribe":
        out = {"units_issued": f.subscribe(a.id, a.amount), "nav_per_unit": f.nav_per_unit}
    elif a.cmd == "redeem":
        out = {"paid": f.redeem(a.id, a.units), "nav_per_unit": f.nav_per_unit}
    elif a.cmd == "target":
        targets, classes = {}, {}
        for k, v in _kv(a.pairs).items():
            sym, _, cls = k.partition(":")
            targets[sym] = float(v)
            if cls:
                classes[sym] = cls
        total = sum(targets.values())
        if abs(total - 1) > 1e-6:
            targets["CASH"] = targets.get("CASH", 0.0) + (1 - total)
            if targets["CASH"] < -1e-9:
                raise SystemExit(f"weights sum to {total:.3f} > 1")
        f.targets = targets; f.symbol_classes.update(classes); out = {"targets": targets}
    elif a.cmd == "mark":
        f.mark({k: float(v) for k, v in _kv(a.pairs).items()}); out = _status(f)
    elif a.cmd == "status":
        out, save = _status(f), False
    elif a.cmd in ("plan", "rebalance"):
        prices = {k: float(v) for k, v in _kv(a.prices).items()}
        regimes = {k: chaos.regime_of(_read_prices(v, "close")) for k, v in _kv(a.regime_csv).items()}
        pl = plan(f, prices, pol, a.venue, regimes or None, None, a.max_step)
        out = {"plan": pl.as_dict(), "regimes": {k: r.as_dict() for k, r in regimes.items()}}
        if a.cmd == "rebalance":
            out["results"] = execute(f, pl, _broker(a.venue, prices), approved=a.approve)
            out["status"] = _status(f)
        else:
            save = False
    elif a.cmd == "fees":
        out = {"management_fee": f.accrue_management_fee(a.days)}
        if a.crystallize:
            out["performance_fee"] = f.crystallize_performance_fee(a.days / 365)
        out["nav_per_unit"] = f.nav_per_unit
    elif a.cmd == "borrow":
        f.borrow(a.amount); out = _status(f)
        if f.leverage > pol.max_leverage + 1e-9:
            raise SystemExit(f"refused: leverage {f.leverage:.2f}x exceeds policy max {pol.max_leverage}x")
    elif a.cmd == "repay":
        f.repay(a.amount); out = _status(f)
    elif a.cmd == "attest":
        out, save = f.attestation(), False
    elif a.cmd == "anchor":
        from .connectors.chain import anchor_nav
        att = f.attestation()
        out = {"tx": anchor_nav(a.vault, att["nav_per_unit"], att["merkle_root"]), **att}
    elif a.cmd == "crm-setup":
        from .connectors.hubspot import HubSpotCRM
        HubSpotCRM().ensure_properties(); out, save = {"ok": True}, False
    elif a.cmd == "crm-sync":
        from .connectors.hubspot import HubSpotCRM
        out = {"synced": HubSpotCRM().sync_fund(f, a.statement)}
    elif a.cmd == "bank":
        from .connectors.bank import PlaidBank
        out, save = [b.__dict__ for b in PlaidBank().balances()], False
    elif a.cmd == "policy":
        changes = _kv(a.pairs)
        for k, v in changes.items():
            if not hasattr(pol, k):
                raise SystemExit(f"unknown policy field {k}")
            cur = getattr(pol, k)
            setattr(pol, k, json.loads(v) if not isinstance(cur, str) else v)
        if changes:
            pol.save(pp)
        out, save = pol.__dict__, False
    else:  # pragma: no cover
        raise SystemExit(a.cmd)

    if save:
        f.save(fp)
    _print(out)


if __name__ == "__main__":
    main(sys.argv[1:])
