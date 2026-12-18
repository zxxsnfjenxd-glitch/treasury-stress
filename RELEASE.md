# Release pack — treasury-stress v0.2.0 (NOT published)

Publishing requires the owner's explicit approval and a donation address
supplied by the owner at publish time. Nothing has been pushed anywhere.

## Repo description (≤255 chars)

Offline crypto-treasury stress test: concentration (HHI), stablecoin
depeg/crash/issuer-freeze scenarios, runway, policy-cap breaches with fix
amounts. Zero-dependency Python, CSV in, cron/CI exit codes. No keys, no network.

## Topics

crypto, treasury, dao, stablecoin, depeg, risk-management, stress-test,
runway, cli, python, zero-dependency, offline

## Release notes v0.2.0

- Fix: USDe issuer inference never matched (asset symbols are upper-cased,
  the lookup key was not); Ethena now inferred like the other stablecoins
- Issuer/chain/custody grouping is case- and whitespace-insensitive, so
  `circle`/`Circle` from merged exports can no longer split one exposure
  and hide a cap breach; freeze targets match case-insensitively too
- Strict policy validation (exit 2, no tracebacks, no silent misreads):
  `"stable_assets": "USDC"` used to iterate into single letters and disable
  stablecoin detection; string/bool/NaN numbers, out-of-range haircuts,
  unknown scenario keys and duplicate scenario names are now rejected;
  absurd amounts (> $1e15) rejected instead of emitting JSON Infinity
- New `STRESS_RUNWAY` finding: any scenario dropping runway below the
  floor is reported with the worst case and the fix amount
- New `SCENARIO_FREEZE_NO_MATCH` finding: a freeze target matching no
  holding (typo / sold position) no longer silently models nothing
- `UNKNOWN_ISSUER` now reported per asset; duplicate rows reported once
- 42 unit tests (was 29)

## Release notes v0.1.0

- Holdings CSV → concentration by asset/issuer/chain/custody (HHI, effective N)
- Built-in scenarios: stable depeg 5%/20%, volatile crash 50%, combined,
  largest-issuer freeze, largest-venue freeze; custom scenarios via policy
- Policy caps (issuer/chain/custody/custodial/stable floor/runway floor) with
  exact dollar fix amounts; exit 0/3/2 for cron/CI
- Issuer inference for known stablecoins; custodial inference with override
- 29 unit tests at v0.1.0, bundled example ($1M treasury, correctly flags 52% Circle
  issuer concentration and 60% single-multisig custody)

## Checklist before publishing

- [ ] Owner approves publishing and supplies crypto donation address
- [ ] Replace `<DONATION_ADDRESS_PLACEHOLDER>` in README with the owner's address
- [ ] Re-run tests on a clean checkout
- [ ] Confirm no real treasury data in examples (bundled example is fictional)
