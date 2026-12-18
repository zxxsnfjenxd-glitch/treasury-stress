#!/usr/bin/env python3
"""treasury-stress: offline stress test for a crypto treasury.

Reads a holdings CSV (you export it from Safe / an exchange / a spreadsheet;
nothing leaves your machine, no keys, no network) and answers:

  * How concentrated is the treasury? (asset / issuer / chain / custody venue,
    Herfindahl index, effective number of positions)
  * What happens under stress? (stablecoin depeg, volatile crash, largest
    stablecoin issuer frozen, largest custody venue frozen, combined)
  * How many months of runway remain in each scenario at a given burn?
  * Which policy caps are breached, and how many dollars must move to fix each?

Exit codes: 0 = no finding at/above --fail-on, 3 = findings, 2 = bad input.
Zero dependencies, Python 3.9+ standard library only.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

__version__ = "0.2.0"

DEFAULT_STABLE_ASSETS = ["USDC", "USDT", "DAI", "USDS", "PYUSD", "FDUSD", "EURC", "USDE"]
# Used only when the CSV leaves `issuer` blank for a known stablecoin.
# Keys are upper-case because asset symbols are upper-cased at parse time
# (v0.1 keyed "USDe", which therefore never matched).
KNOWN_ISSUERS = {
    "USDC": "Circle", "EURC": "Circle", "USDT": "Tether", "DAI": "Sky",
    "USDS": "Sky", "PYUSD": "Paxos", "FDUSD": "First Digital", "USDE": "Ethena",
}
BUILTIN_SCENARIO_NAMES = {"stable_depeg_5", "stable_depeg_20",
                          "volatile_crash_50", "combined_crash"}
SCENARIO_KEYS = {"name", "stable_haircut_pct", "volatile_haircut_pct",
                 "freeze_issuer", "freeze_custody"}
# Sanity ceiling: beyond this, float() conversion overflows to inf and the
# JSON report would contain non-standard Infinity. No real treasury is here.
MAX_AMOUNT_USD = Decimal("1e15")
DEFAULT_CUSTODIAL_KEYWORDS = [
    "exchange", "cex", "binance", "coinbase", "kraken", "okx", "bybit",
    "bank", "custodian", "broker", "bitgo", "anchorage",
]
DEFAULT_POLICY = {
    "max_issuer_pct": 40.0,       # single stablecoin issuer, % of total
    "max_chain_pct": 60.0,        # single chain, % of total
    "max_custody_pct": 50.0,      # single custody venue/wallet, % of total
    "max_custodial_pct": 30.0,    # all custodial venues combined, % of total
    "min_stable_pct": 50.0,       # stablecoins, % of total
    "min_runway_months": 12.0,    # stablecoin runway at monthly burn
    "monthly_burn_usd": None,
    "stable_assets": DEFAULT_STABLE_ASSETS,
    "custodial_keywords": DEFAULT_CUSTODIAL_KEYWORDS,
    "scenarios": [],              # extra custom scenarios, see README
}
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}
REQUIRED_COLUMNS = {"asset", "chain", "custody", "amount_usd"}


class InputError(Exception):
    pass


@dataclass
class Holding:
    label: str
    asset: str
    issuer: str
    chain: str
    custody: str
    amount: Decimal
    is_stable: bool
    is_custodial: bool
    issuer_inferred: bool = False


@dataclass
class Finding:
    severity: str
    code: str
    message: str
    fix_usd: float | None = None  # dollars to move/add to clear the breach


def _dec(raw, what):
    try:
        value = Decimal(str(raw).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, AttributeError):
        raise InputError(f"invalid number for {what}: {raw!r}")
    if not value.is_finite() or abs(value) > MAX_AMOUNT_USD:
        raise InputError(f"number out of range for {what}: {raw!r}")
    return value


def _norm(name):
    """Grouping key for issuer/chain/custody: case- and whitespace-insensitive,
    so 'circle'/'Circle' or 'ops  multisig'/'ops multisig' from different
    exports cannot split one exposure into two and hide a cap breach."""
    return " ".join(str(name).split()).casefold()


def _display(name):
    return " ".join(str(name).split())


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v)


def load_policy(path=None, burn_override=None):
    policy = dict(DEFAULT_POLICY)
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                user = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise InputError(f"cannot read policy {path}: {exc}")
        if not isinstance(user, dict):
            raise InputError("policy must be a JSON object")
        unknown = set(user) - set(DEFAULT_POLICY)
        if unknown:
            raise InputError(f"unknown policy keys: {sorted(unknown)}")
        policy.update(user)
    if burn_override is not None:
        policy["monthly_burn_usd"] = burn_override
    for key in ("max_issuer_pct", "max_chain_pct", "max_custody_pct",
                "max_custodial_pct", "min_stable_pct"):
        if not _is_number(policy[key]) or not 0 <= policy[key] <= 100:
            raise InputError(f"policy {key} must be a number in [0, 100]")
    if not _is_number(policy["min_runway_months"]) \
            or policy["min_runway_months"] < 0:
        raise InputError("policy min_runway_months must be a number >= 0")
    burn = policy["monthly_burn_usd"]
    if burn is not None and (not _is_number(burn) or burn < 0):
        raise InputError("monthly_burn_usd must be a number >= 0")
    for key in ("stable_assets", "custodial_keywords"):
        v = policy[key]
        # A bare string here used to iterate into single characters
        # ("USDC" -> U/S/D/C) and silently disable stablecoin detection.
        if not isinstance(v, list) or not all(
                isinstance(x, str) and x.strip() for x in v):
            raise InputError(f"policy {key} must be a list of non-empty strings")
    policy["stable_assets"] = sorted({a.strip().upper()
                                       for a in policy["stable_assets"]})
    policy["custodial_keywords"] = sorted({k.strip().lower()
                                            for k in policy["custodial_keywords"]})
    policy["scenarios"] = _validate_scenarios(policy["scenarios"])
    return policy


def _validate_scenarios(scenarios):
    if not isinstance(scenarios, list):
        raise InputError("policy scenarios must be a list")
    seen = set()
    for spec in scenarios:
        if not isinstance(spec, dict):
            raise InputError("each custom scenario must be a JSON object")
        unknown = set(spec) - SCENARIO_KEYS
        if unknown:
            raise InputError(f"unknown scenario keys: {sorted(unknown)}")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip():
            raise InputError("each custom scenario needs a non-empty 'name'")
        if name in BUILTIN_SCENARIO_NAMES or name in seen:
            raise InputError(f"duplicate scenario name: {name!r}")
        seen.add(name)
        for key in ("stable_haircut_pct", "volatile_haircut_pct"):
            if key in spec and (not _is_number(spec[key])
                                or not 0 <= spec[key] <= 100):
                raise InputError(
                    f"scenario {name!r}: {key} must be a number in [0, 100]")
        for key in ("freeze_issuer", "freeze_custody"):
            if spec.get(key) is not None and not (
                    isinstance(spec[key], str) and spec[key].strip()):
                raise InputError(
                    f"scenario {name!r}: {key} must be a non-empty string")
    return scenarios


def parse_holdings(rows, policy):
    """rows: iterable of dicts (csv.DictReader). Returns list[Holding]."""
    holdings, seen = [], {}
    duplicates, dup_keys = [], set()
    # First-seen display spelling wins per normalized issuer/chain/custody.
    canon = {"issuer": {}, "chain": {}, "custody": {}}

    def canonical(dim, name):
        return canon[dim].setdefault(_norm(name), _display(name))

    for i, row in enumerate(rows, start=2):  # line 1 is the header
        if row is None or all(not str(v or "").strip()
                               for v in row.values() if not isinstance(v, list)):
            continue
        asset = (row.get("asset") or "").strip().upper()
        chain = canonical("chain", row.get("chain") or "")
        custody = canonical("custody", row.get("custody") or "")
        if not asset or not chain or not custody:
            raise InputError(f"line {i}: asset, chain and custody are required")
        amount = _dec(row.get("amount_usd"), f"amount_usd line {i}")
        if amount < 0:
            raise InputError(f"line {i}: amount_usd must not be negative")
        if amount == 0:
            continue
        is_stable = asset in policy["stable_assets"]
        issuer = (row.get("issuer") or "").strip()
        inferred = False
        if not issuer and asset in KNOWN_ISSUERS:
            issuer, inferred = KNOWN_ISSUERS[asset], True
        if issuer:
            issuer = canonical("issuer", issuer)
        custody_type = (row.get("custody_type") or "").strip().lower()
        if custody_type:
            if custody_type not in ("self", "custodial"):
                raise InputError(f"line {i}: custody_type must be 'self' or 'custodial'")
            is_custodial = custody_type == "custodial"
        else:
            low = custody.lower()
            is_custodial = any(k in low for k in policy["custodial_keywords"])
        h = Holding(label=(row.get("label") or "").strip(), asset=asset,
                    issuer=issuer, chain=chain, custody=custody, amount=amount,
                    is_stable=is_stable, is_custodial=is_custodial,
                    issuer_inferred=inferred)
        key = (_norm(h.label), h.asset, _norm(h.chain), _norm(h.custody))
        if key in seen and key not in dup_keys:
            dup_keys.add(key)
            duplicates.append((h.label, h.asset, h.chain, h.custody))
        seen[key] = True
        holdings.append(h)
    if not holdings:
        raise InputError("no holdings with a positive amount_usd")
    return holdings, duplicates


def load_holdings(path, policy):
    try:
        fh = open(path, newline="", encoding="utf-8-sig") if path != "-" else sys.stdin
    except OSError as exc:
        raise InputError(f"cannot open {path}: {exc}")
    with fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise InputError("holdings CSV is empty")
        cols = {c.strip().lower() for c in reader.fieldnames if c}
        missing = REQUIRED_COLUMNS - cols
        if missing:
            raise InputError(f"holdings CSV missing columns: {sorted(missing)} "
                             f"(required: asset, chain, custody, amount_usd)")
        rows = [{(k or "").strip().lower(): v for k, v in r.items()} for r in reader]
    return parse_holdings(rows, policy)


def _exposures(holdings, key):
    totals = defaultdict(Decimal)
    for h in holdings:
        totals[key(h)] += h.amount
    total = sum(totals.values())
    out = [{"name": name, "amount_usd": float(amt),
            "pct": float(amt / total * 100)} for name, amt in totals.items()]
    return sorted(out, key=lambda e: -e["amount_usd"])


def _hhi(exposures):
    """Herfindahl index 0..10000 and effective number of positions."""
    shares = [e["pct"] / 100 for e in exposures]
    hhi = sum(s * s for s in shares) * 10000
    return round(hhi), (round(1 / sum(s * s for s in shares), 2) if shares else 0)


def run_scenario(holdings, name, stable_haircut=0.0, volatile_haircut=0.0,
                 freeze_issuer=None, freeze_custody=None, burn=None):
    """Freeze = value still exists but is illiquid (excluded from liquid/runway);
    haircut = value lost. Runway is counted on liquid stablecoins only."""
    total = sum(h.amount for h in holdings)
    stressed = Decimal(0)
    liquid_stable = Decimal(0)
    freeze_matched = None  # None = no freeze requested
    for h in holdings:
        haircut = stable_haircut if h.is_stable else volatile_haircut
        value = h.amount * (Decimal(1) - Decimal(str(haircut)) / 100)
        stressed += value
        frozen = (freeze_issuer and _norm(h.issuer) == _norm(freeze_issuer)) or \
                 (freeze_custody and _norm(h.custody) == _norm(freeze_custody))
        if freeze_issuer or freeze_custody:
            freeze_matched = bool(freeze_matched or frozen)
        if h.is_stable and not frozen:
            liquid_stable += value
    loss = total - stressed
    return {
        "name": name,
        "stressed_value_usd": float(stressed),
        "loss_usd": float(loss),
        "loss_pct": float(loss / total * 100),
        "liquid_stable_usd": float(liquid_stable),
        "runway_months": (float(liquid_stable) / burn) if burn else None,
        # False means the freeze target matched no holding (typo, or the
        # position was sold) — the scenario then silently models nothing,
        # so analyze() raises a finding instead of letting it pass.
        "freeze_matched": freeze_matched,
    }


def analyze(holdings, duplicates, policy):
    total = sum(h.amount for h in holdings)
    stable = sum(h.amount for h in holdings if h.is_stable)
    custodial = sum(h.amount for h in holdings if h.is_custodial)
    burn = policy["monthly_burn_usd"]
    burn = float(burn) if burn else None

    by_asset = _exposures(holdings, lambda h: h.asset)
    by_issuer = _exposures([h for h in holdings if h.is_stable],
                           lambda h: h.issuer or "(unknown)") if stable else []
    by_chain = _exposures(holdings, lambda h: h.chain)
    by_custody = _exposures(holdings, lambda h: h.custody)

    findings = []

    def cap_check(exposures, cap, code, what, base_total):
        for e in exposures:
            pct_of_total = e["amount_usd"] / float(total) * 100
            if pct_of_total > cap:
                excess = e["amount_usd"] - cap / 100 * float(total)
                findings.append(Finding(
                    "high", code,
                    f"{what} {e['name']!r} is {pct_of_total:.1f}% of treasury "
                    f"(cap {cap:g}%)", fix_usd=round(excess, 2)))

    cap_check(by_issuer, policy["max_issuer_pct"], "ISSUER_CONCENTRATION",
              "stablecoin issuer", total)
    cap_check(by_chain, policy["max_chain_pct"], "CHAIN_CONCENTRATION", "chain", total)
    cap_check(by_custody, policy["max_custody_pct"], "CUSTODY_CONCENTRATION",
              "custody venue", total)

    custodial_pct = float(custodial / total * 100)
    if custodial_pct > policy["max_custodial_pct"]:
        findings.append(Finding(
            "high", "CUSTODIAL_EXPOSURE",
            f"custodial venues hold {custodial_pct:.1f}% of treasury "
            f"(cap {policy['max_custodial_pct']:g}%)",
            fix_usd=round(float(custodial) - policy["max_custodial_pct"] / 100 * float(total), 2)))

    stable_pct = float(stable / total * 100)
    if stable_pct < policy["min_stable_pct"]:
        need = policy["min_stable_pct"] / 100 * float(total) - float(stable)
        findings.append(Finding(
            "medium", "LOW_STABLE_SHARE",
            f"stablecoins are {stable_pct:.1f}% of treasury "
            f"(floor {policy['min_stable_pct']:g}%)", fix_usd=round(need, 2)))

    runway = float(stable) / burn if burn else None
    if burn and runway < policy["min_runway_months"]:
        findings.append(Finding(
            "high", "SHORT_RUNWAY",
            f"stablecoin runway is {runway:.1f} months at ${burn:,.0f}/mo burn "
            f"(floor {policy['min_runway_months']:g})",
            fix_usd=round(policy["min_runway_months"] * burn - float(stable), 2)))

    for asset in sorted({h.asset for h in holdings
                         if h.is_stable and not h.issuer}):
        findings.append(Finding(
            "medium", "UNKNOWN_ISSUER",
            f"stablecoin {asset} has no issuer recorded; "
            "issuer concentration cannot be checked for it"))
    for key in duplicates:
        findings.append(Finding(
            "low", "DUPLICATE_ROW",
            f"duplicate holding row {key}; check for double-counting"))

    scenarios = [
        run_scenario(holdings, "stable_depeg_5", stable_haircut=5, burn=burn),
        run_scenario(holdings, "stable_depeg_20", stable_haircut=20, burn=burn),
        run_scenario(holdings, "volatile_crash_50", volatile_haircut=50, burn=burn),
        run_scenario(holdings, "combined_crash", stable_haircut=10,
                     volatile_haircut=50, burn=burn),
    ]
    if by_issuer and by_issuer[0]["name"] != "(unknown)":
        scenarios.append(run_scenario(
            holdings, f"issuer_freeze:{by_issuer[0]['name']}",
            freeze_issuer=by_issuer[0]["name"], burn=burn))
    if by_custody:
        scenarios.append(run_scenario(
            holdings, f"custody_freeze:{by_custody[0]['name']}",
            freeze_custody=by_custody[0]["name"], burn=burn))
    for spec in _validate_scenarios(policy["scenarios"]):
        scenarios.append(run_scenario(
            holdings, spec["name"],
            stable_haircut=float(spec.get("stable_haircut_pct", 0)),
            volatile_haircut=float(spec.get("volatile_haircut_pct", 0)),
            freeze_issuer=spec.get("freeze_issuer"),
            freeze_custody=spec.get("freeze_custody"), burn=burn))

    for s in scenarios:
        if s["freeze_matched"] is False:
            findings.append(Finding(
                "medium", "SCENARIO_FREEZE_NO_MATCH",
                f"scenario {s['name']!r}: freeze target matches no holding "
                "(typo, or the position was sold); it models no freeze"))
    if burn:
        breaching = [s for s in scenarios
                     if s["runway_months"] < policy["min_runway_months"]]
        if breaching:
            worst = min(breaching, key=lambda s: s["runway_months"])
            findings.append(Finding(
                "medium", "STRESS_RUNWAY",
                f"{len(breaching)} of {len(scenarios)} scenarios drop runway "
                f"below the {policy['min_runway_months']:g}-month floor; "
                f"worst is {worst['name']!r} at "
                f"{worst['runway_months']:.1f} months",
                fix_usd=round(policy["min_runway_months"] * burn
                              - worst["liquid_stable_usd"], 2)))

    concentration = {}
    for name, exp in (("asset", by_asset), ("issuer", by_issuer),
                      ("chain", by_chain), ("custody", by_custody)):
        hhi, eff = _hhi(exp) if exp else (0, 0)
        concentration[name] = {"hhi": hhi, "effective_n": eff, "exposures": exp}

    findings.sort(key=lambda f: -SEVERITY_RANK[f.severity])
    return {
        "total_usd": float(total),
        "stable_usd": float(stable),
        "stable_pct": round(stable_pct, 2),
        "volatile_usd": float(total - stable),
        "custodial_usd": float(custodial),
        "custodial_pct": round(custodial_pct, 2),
        "monthly_burn_usd": burn,
        "runway_months": round(runway, 2) if runway is not None else None,
        "positions": len(holdings),
        "concentration": concentration,
        "scenarios": scenarios,
        "findings": [{"severity": f.severity, "code": f.code,
                      "message": f.message, "fix_usd": f.fix_usd} for f in findings],
    }


def render_text(r):
    lines = [
        f"Treasury total: ${r['total_usd']:,.2f}  "
        f"(stable ${r['stable_usd']:,.2f} = {r['stable_pct']:.1f}%, "
        f"volatile ${r['volatile_usd']:,.2f}, custodial {r['custodial_pct']:.1f}%)",
    ]
    if r["runway_months"] is not None:
        lines.append(f"Stablecoin runway: {r['runway_months']:.1f} months "
                     f"at ${r['monthly_burn_usd']:,.0f}/mo burn")
    for dim in ("asset", "issuer", "chain", "custody"):
        c = r["concentration"][dim]
        if not c["exposures"]:
            continue
        top = ", ".join(f"{e['name']} {e['pct']:.1f}%" for e in c["exposures"][:4])
        lines.append(f"{dim:8s} HHI {c['hhi']:5d}  effective N {c['effective_n']}  {top}")
    lines.append("\nScenarios (runway = liquid stablecoins / burn):")
    for s in r["scenarios"]:
        rw = f"{s['runway_months']:.1f} mo" if s["runway_months"] is not None else "n/a"
        mark = "  !FREEZE-NO-MATCH" if s.get("freeze_matched") is False else ""
        lines.append(f"  {s['name']:28s} value ${s['stressed_value_usd']:>14,.2f}  "
                     f"loss {s['loss_pct']:5.1f}%  liquid stable "
                     f"${s['liquid_stable_usd']:>14,.2f}  runway {rw}{mark}")
    if r["findings"]:
        lines.append("\nFindings:")
        for f in r["findings"]:
            fix = f"  -> move/add ${f['fix_usd']:,.2f}" if f["fix_usd"] else ""
            lines.append(f"  [{f['severity'].upper()}] {f['code']}: {f['message']}{fix}")
    else:
        lines.append("\nFindings: none. Treasury is inside every policy cap.")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="treasury-stress",
        description="Offline crypto-treasury concentration + stress test.")
    p.add_argument("holdings", help="holdings CSV path, or - for stdin")
    p.add_argument("--policy", help="policy JSON path (defaults in README)")
    p.add_argument("--burn", type=float, help="monthly burn in USD (overrides policy)")
    p.add_argument("--json", action="store_true", help="emit JSON instead of text")
    p.add_argument("--fail-on", choices=["high", "medium", "low", "none"],
                   default="high", help="exit 3 if a finding at/above this severity")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args(argv)
    try:
        policy = load_policy(args.policy, burn_override=args.burn)
        holdings, duplicates = load_holdings(args.holdings, policy)
        result = analyze(holdings, duplicates, policy)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else render_text(result))
    if args.fail_on != "none":
        threshold = SEVERITY_RANK[args.fail_on]
        if any(SEVERITY_RANK[f["severity"]] >= threshold for f in result["findings"]):
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
