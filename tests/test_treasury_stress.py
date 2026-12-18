import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import treasury_stress as ts

ROOT = os.path.join(os.path.dirname(__file__), "..")


def rows(*tuples):
    keys = ["label", "asset", "issuer", "chain", "custody", "custody_type", "amount_usd"]
    return [dict(zip(keys, t)) for t in tuples]


def analyze(tuples, **policy_over):
    policy = ts.load_policy()
    policy.update(policy_over)
    holdings, dups = ts.parse_holdings(rows(*tuples), policy)
    return ts.analyze(holdings, dups, policy)


EXAMPLE = [
    ("ops", "USDC", "Circle", "base", "ops multisig", "self", "420000"),
    ("ops", "USDT", "Tether", "ethereum", "ops multisig", "self", "180000"),
    ("res", "ETH", "", "ethereum", "reserve multisig", "self", "300000"),
    ("float", "USDC", "Circle", "ethereum", "Coinbase exchange", "custodial", "100000"),
]


class TestTotals(unittest.TestCase):
    def test_totals_and_runway(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000)
        self.assertEqual(r["total_usd"], 1_000_000)
        self.assertEqual(r["stable_pct"], 70.0)
        self.assertEqual(r["custodial_pct"], 10.0)
        self.assertEqual(r["runway_months"], 14.0)

    def test_no_burn_runway_none(self):
        r = analyze(EXAMPLE)
        self.assertIsNone(r["runway_months"])
        self.assertTrue(all(s["runway_months"] is None for s in r["scenarios"]))

    def test_money_formats_and_zero_rows_skipped(self):
        r = analyze([("a", "USDC", "", "base", "safe", "self", "$1,000"),
                     ("b", "ETH", "", "base", "safe", "self", "0")])
        self.assertEqual(r["total_usd"], 1000)
        self.assertEqual(r["positions"], 1)

    def test_issuer_inferred_for_known_stable(self):
        r = analyze([("a", "USDC", "", "base", "safe", "self", "100")])
        self.assertEqual(r["concentration"]["issuer"]["exposures"][0]["name"], "Circle")
        self.assertNotIn("UNKNOWN_ISSUER", [f["code"] for f in r["findings"]])

    def test_unknown_stable_issuer_flagged(self):
        r = analyze([("a", "USDC", "", "base", "safe", "self", "100")],
                    stable_assets=["USDC"])
        # Circle inferred, so use a custom stable with no known issuer instead
        r = analyze([("a", "XYZUSD", "", "base", "safe", "self", "100")],
                    stable_assets=["XYZUSD"])
        self.assertIn("UNKNOWN_ISSUER", [f["code"] for f in r["findings"]])

    def test_custodial_inferred_from_venue_name(self):
        r = analyze([("a", "USDC", "Circle", "base", "Binance exchange", "", "100")])
        self.assertEqual(r["custodial_pct"], 100.0)

    def test_custody_type_overrides_name(self):
        r = analyze([("a", "USDC", "Circle", "base", "Binance-named safe", "self", "100")])
        self.assertEqual(r["custodial_pct"], 0.0)


class TestConcentration(unittest.TestCase):
    def test_hhi_single_position(self):
        r = analyze([("a", "ETH", "", "ethereum", "safe", "self", "100")])
        self.assertEqual(r["concentration"]["asset"]["hhi"], 10000)
        self.assertEqual(r["concentration"]["asset"]["effective_n"], 1.0)

    def test_hhi_two_equal(self):
        r = analyze([("a", "ETH", "", "ethereum", "safe1", "self", "50"),
                     ("b", "BTC", "", "bitcoin", "safe2", "self", "50")])
        self.assertEqual(r["concentration"]["asset"]["hhi"], 5000)
        self.assertEqual(r["concentration"]["asset"]["effective_n"], 2.0)

    def test_issuer_cap_fix_amount(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000)
        f = [x for x in r["findings"] if x["code"] == "ISSUER_CONCENTRATION"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["fix_usd"], 120000)  # 520k Circle - 40% of 1M

    def test_custody_cap_fix_amount(self):
        r = analyze(EXAMPLE)
        f = [x for x in r["findings"] if x["code"] == "CUSTODY_CONCENTRATION"]
        self.assertEqual(f[0]["fix_usd"], 100000)  # 600k ops - 50% of 1M

    def test_inside_caps_no_high_findings(self):
        r = analyze([
            ("a", "USDC", "Circle", "base", "safe1", "self", "300"),
            ("b", "USDT", "Tether", "ethereum", "safe2", "self", "300"),
            ("c", "ETH", "", "arbitrum", "safe3", "self", "400"),
        ], monthly_burn_usd=10)
        self.assertEqual([f for f in r["findings"] if f["severity"] == "high"], [])

    def test_low_stable_and_short_runway(self):
        r = analyze([("a", "ETH", "", "ethereum", "safe", "self", "900"),
                     ("b", "USDC", "Circle", "base", "safe2", "self", "100")],
                    monthly_burn_usd=50)
        codes = {f["code"]: f for f in r["findings"]}
        self.assertEqual(codes["LOW_STABLE_SHARE"]["fix_usd"], 400)   # to 50% of 1000
        self.assertEqual(codes["SHORT_RUNWAY"]["fix_usd"], 500)       # 12*50 - 100

    def test_duplicate_row_flagged(self):
        r = analyze([("a", "ETH", "", "ethereum", "safe", "self", "10"),
                     ("a", "ETH", "", "ethereum", "safe", "self", "10")])
        self.assertIn("DUPLICATE_ROW", [f["code"] for f in r["findings"]])


class TestScenarios(unittest.TestCase):
    def setUp(self):
        self.r = analyze(EXAMPLE, monthly_burn_usd=50000)
        self.s = {x["name"]: x for x in self.r["scenarios"]}

    def test_depeg(self):
        self.assertEqual(self.s["stable_depeg_20"]["loss_usd"], 140000)
        self.assertEqual(self.s["stable_depeg_5"]["runway_months"], 13.3)

    def test_volatile_crash_only_hits_volatile(self):
        self.assertEqual(self.s["volatile_crash_50"]["loss_usd"], 150000)
        self.assertEqual(self.s["volatile_crash_50"]["liquid_stable_usd"], 700000)

    def test_combined(self):
        self.assertEqual(self.s["combined_crash"]["loss_usd"], 220000)

    def test_issuer_freeze_illiquid_not_lost(self):
        s = self.s["issuer_freeze:Circle"]
        self.assertEqual(s["loss_usd"], 0)
        self.assertEqual(s["liquid_stable_usd"], 180000)  # only USDT left liquid
        self.assertEqual(s["runway_months"], 3.6)

    def test_custody_freeze(self):
        s = self.s["custody_freeze:ops multisig"]
        self.assertEqual(s["liquid_stable_usd"], 100000)
        self.assertEqual(s["runway_months"], 2.0)

    def test_custom_scenario_from_policy(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000, scenarios=[
            {"name": "freeze_plus_crash", "freeze_issuer": "Circle",
             "volatile_haircut_pct": 50}])
        s = {x["name"]: x for x in r["scenarios"]}["freeze_plus_crash"]
        self.assertEqual(s["stressed_value_usd"], 850000)
        self.assertEqual(s["liquid_stable_usd"], 180000)


class TestInputErrors(unittest.TestCase):
    def test_negative_amount(self):
        with self.assertRaises(ts.InputError):
            analyze([("a", "ETH", "", "ethereum", "safe", "self", "-5")])

    def test_bad_amount(self):
        with self.assertRaises(ts.InputError):
            analyze([("a", "ETH", "", "ethereum", "safe", "self", "lots")])

    def test_empty_holdings(self):
        with self.assertRaises(ts.InputError):
            analyze([("a", "ETH", "", "ethereum", "safe", "self", "0")])

    def test_bad_custody_type(self):
        with self.assertRaises(ts.InputError):
            analyze([("a", "ETH", "", "ethereum", "safe", "maybe", "5")])

    def test_unknown_policy_key(self):
        with self.assertRaises(ts.InputError):
            path = os.path.join(ROOT, "examples", "_bad_policy.json")
            with open(path, "w") as fh:
                json.dump({"max_issuer_percent": 40}, fh)
            try:
                ts.load_policy(path)
            finally:
                os.remove(path)

    def test_cap_out_of_range(self):
        path = os.path.join(ROOT, "examples", "_bad_policy.json")
        with open(path, "w") as fh:
            json.dump({"max_issuer_pct": 140}, fh)
        try:
            with self.assertRaises(ts.InputError):
                ts.load_policy(path)
        finally:
            os.remove(path)


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "treasury_stress.py"), *args],
            capture_output=True, text=True)

    def test_example_exit3_and_json(self):
        p = self.run_cli(os.path.join(ROOT, "examples", "holdings.csv"),
                         "--policy", os.path.join(ROOT, "examples", "policy.json"),
                         "--json")
        self.assertEqual(p.returncode, 3)  # issuer + custody caps breached
        r = json.loads(p.stdout)
        self.assertEqual(r["total_usd"], 1_000_000)
        self.assertIn("circle_freeze_plus_crash", [s["name"] for s in r["scenarios"]])

    def test_fail_on_none_exit0(self):
        p = self.run_cli(os.path.join(ROOT, "examples", "holdings.csv"),
                         "--fail-on", "none")
        self.assertEqual(p.returncode, 0)
        self.assertIn("ISSUER_CONCENTRATION", p.stdout)

    def test_missing_file_exit2(self):
        p = self.run_cli(os.path.join(ROOT, "examples", "nope.csv"))
        self.assertEqual(p.returncode, 2)


def load_policy_obj(obj):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(obj, fh)
        path = fh.name
    try:
        return ts.load_policy(path)
    finally:
        os.remove(path)


class TestV02Hardening(unittest.TestCase):
    def test_usde_issuer_inferred(self):
        # v0.1 keyed KNOWN_ISSUERS["USDe"] but assets are upper-cased.
        r = analyze([("a", "USDe", "", "ethereum", "safe", "self", "100")])
        self.assertEqual(
            r["concentration"]["issuer"]["exposures"][0]["name"], "Ethena")

    def test_case_and_whitespace_do_not_split_exposures(self):
        r = analyze([
            ("a", "USDC", "circle", "Ethereum", "Ops  Safe", "self", "60"),
            ("b", "USDC", "Circle", "ethereum", "ops safe", "self", "40"),
        ])
        for dim in ("issuer", "chain", "custody"):
            exp = r["concentration"][dim]["exposures"]
            self.assertEqual(len(exp), 1, dim)
            self.assertEqual(exp[0]["pct"], 100.0, dim)
        codes = [f["code"] for f in r["findings"]]
        self.assertIn("CHAIN_CONCENTRATION", codes)  # hidden by the split in v0.1

    def test_stable_assets_bare_string_rejected(self):
        with self.assertRaises(ts.InputError):
            load_policy_obj({"stable_assets": "USDC"})

    def test_string_and_bool_and_nan_policy_numbers_rejected(self):
        for obj in ({"monthly_burn_usd": "50000"}, {"max_issuer_pct": True},
                    {"min_runway_months": "12"}, {"min_runway_months": -1}):
            with self.assertRaises(ts.InputError, msg=str(obj)):
                load_policy_obj(obj)
        with self.assertRaises(ts.InputError):
            ts.load_policy(burn_override=math.nan)
        with self.assertRaises(ts.InputError):
            ts.load_policy(burn_override=-5)

    def test_absurd_amount_rejected(self):
        with self.assertRaises(ts.InputError):
            analyze([("a", "USDC", "", "base", "safe", "self", "1e999")])

    def test_scenario_validation(self):
        for spec in ({"name": "x", "stable_haircut_pct": 150},
                     {"name": "x", "stable_haircut_pct": "abc"},
                     {"name": "x", "freeze_issur": "Circle"},
                     {"name": "stable_depeg_5"},
                     {"name": ""}):
            with self.assertRaises(ts.InputError, msg=str(spec)):
                analyze(EXAMPLE, scenarios=[spec])
        with self.assertRaises(ts.InputError):  # duplicate custom names
            analyze(EXAMPLE, scenarios=[{"name": "x"}, {"name": "x"}])

    def test_freeze_typo_flagged_not_silent(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000, scenarios=[
            {"name": "typo", "freeze_issuer": "Circl"}])
        s = {x["name"]: x for x in r["scenarios"]}["typo"]
        self.assertIs(s["freeze_matched"], False)
        self.assertIn("SCENARIO_FREEZE_NO_MATCH",
                      [f["code"] for f in r["findings"]])

    def test_freeze_match_is_case_insensitive(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000, scenarios=[
            {"name": "lower", "freeze_issuer": "circle"}])
        s = {x["name"]: x for x in r["scenarios"]}["lower"]
        self.assertIs(s["freeze_matched"], True)
        self.assertEqual(s["liquid_stable_usd"], 180000)

    def test_stress_runway_finding(self):
        r = analyze(EXAMPLE, monthly_burn_usd=50000)
        f = [x for x in r["findings"] if x["code"] == "STRESS_RUNWAY"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "medium")
        # worst = custody freeze, 100k liquid; 12*50k - 100k = 500k
        self.assertEqual(f[0]["fix_usd"], 500000)

    def test_no_stress_runway_when_all_scenarios_pass(self):
        r = analyze([
            ("a", "USDC", "Circle", "base", "safe1", "self", "300"),
            ("b", "USDT", "Tether", "ethereum", "safe2", "self", "300"),
            ("c", "ETH", "", "arbitrum", "safe3", "self", "400"),
        ], monthly_burn_usd=10)
        self.assertNotIn("STRESS_RUNWAY", [f["code"] for f in r["findings"]])

    def test_unknown_issuer_per_asset(self):
        r = analyze([("a", "AAAUSD", "", "base", "safe", "self", "10"),
                     ("b", "BBBUSD", "", "base", "safe2", "self", "10")],
                    stable_assets=["AAAUSD", "BBBUSD"])
        msgs = [f["message"] for f in r["findings"]
                if f["code"] == "UNKNOWN_ISSUER"]
        self.assertEqual(len(msgs), 2)

    def test_duplicate_reported_once(self):
        r = analyze([("a", "ETH", "", "ethereum", "safe", "self", "10")] * 3)
        dups = [f for f in r["findings"] if f["code"] == "DUPLICATE_ROW"]
        self.assertEqual(len(dups), 1)

    def test_cli_bad_policy_exit2_no_traceback(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False) as fh:
            json.dump({"monthly_burn_usd": "50000"}, fh)
            path = fh.name
        try:
            p = subprocess.run(
                [sys.executable, os.path.join(ROOT, "treasury_stress.py"),
                 os.path.join(ROOT, "examples", "holdings.csv"),
                 "--policy", path], capture_output=True, text=True)
        finally:
            os.remove(path)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
