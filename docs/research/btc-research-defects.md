# BTC research defect register

The gap audit scopes the BTC backtest-to-Paper path at main `10c2c71c`.
The owner-run proof covered 263,520 BTCUSDT 1m bars for April–September 2023;
it recorded zero orders, trading authority NONE and PIPELINE_PROOF_ONLY.
This register records engineering evidence and draft status. [Gap audit](https://github.com/scannercrypto0-gif/super-kumo-v8/issues/335#issuecomment-7373132204)

## Gaps at the audited main

| Gap | Defect | Status |
| --- | --- | --- |
| A | No standalone warehouse research backtest report. | Runner in draft #390. |
| B | No qualified closed-candle-to-durable-Paper runner. | Runner in draft #393. Real qualification still requires its separate evidence. |
| C | Macro context missing several verifiable public data sources. | #392 adds constrained FRED capture and explicit UNAVAILABLE fields. Additional source admissibility remains open. |
| D | No descriptive breakdown by market state. | Offline reporting proposed in #392 and integrated runner coverage proposed in #395. |
| E | Frozen paired research results not packaged for qualification rehearsal. | #391 adds the plan; #397 proposes a synthetic packaging rehearsal. Independent trust, Audit, prospective evidence and exact owner authorization remain outstanding for real Paper. |
| F | Atlas Shadow entry point disconnected from the matched warehouse replay. | Retrospective CLI integration proposed in #396. |

## AUDIT rounds 1–3

Round 1 identified the numbered defects below on the original drafts.
Round 2 reviewed their clean-history replacements and recorded remaining
closure conditions. Round 3 recorded bounded code and CI acceptance on
the exact listed heads. These statuses are specific to those heads.

| Defect | Round 1 concern | Round 2 residual | Round 3 status |
| --- | --- | --- | --- |
| Shared history | Synthetic fixture triggered Gitleaks across fetched refs. | Clean replacement history separated the fixture commit. | Replacement histories scanned green. |
| R386-01, R386-02 | Owner drive boundary, Holdout-safe inventory and socket guard. | Path aliases and pending archive publication; scoped fingerprint limitation. | Code/CI correction recorded on `6b1a8279855101d33f2a00046fd1ec575e3af830`. Actual Windows alias behavior unverified. |
| R387-01–04 | Owner output scope, Holdout-safe inventory, preflight records and trial budget. | Real path guards, pending publication, rejected identity and budget across a re-freeze. | Code/CI correction recorded on `955d2f51021adbd8ca20008317920afac7eb51b5`. Requires intact budget ledger. |
| R388-01–04 | Separate opt-in capture, field provenance, E: scope and crash-safe chunk reuse. | Order-dependent older capture conflicts and stale scratch cleanup; Windows durability degraded. | Code/CI correction recorded on `cbd2c3b84b9bbaba42d7a954248302a4c81c6154`. Windows power loss and real FRED data unverified. |
| R389-01–05 | Whole-run scoped inventory, owner root, journal interruption recovery, actual signed synthetic admission and costs. | Canonical approved root and shared market-source validation. Foreign torn journal remains refused. | Code/CI correction recorded on `6be7e2df9a6a2777dc4f6382adbca3864477c59f`. Custody and quiescent warehouse assumptions remain. |

[Runner round 2](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/390#issuecomment-7375890446) · [Paired plan round 2](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/391#issuecomment-7375891187) · [Market round 2](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/392#issuecomment-7375892014) · [Paper round 2](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/393#issuecomment-7375892788)

[Runner round 3](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/390#issuecomment-7376848857) · [Paired plan round 3](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/391#issuecomment-7376849651) · [Market round 3](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/392#issuecomment-7376880479) · [Paper round 3](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/393#issuecomment-7376881371)
