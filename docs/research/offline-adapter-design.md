# AQL-DESIGN-OFFLINE-ADAPTER-001

**Design proposal, not an operational approval**

## Goal

Evaluate the system's versioned strategies on verified historical warehouse data. The standalone BTC EMA is a separate research path. This proposal connects the existing Strategy Plugin, Offline Service and Factory through one version-pinned adapter.

## Handoff

| Stage | Existing contract | Proposed adapter responsibility |
|---|---|---|
| Strategy Plugin | [Plugin registration, evaluation and Factory batch verification](../../tools/scanner_strategy_f/research_strategy_plugin.py) | Bind the exact strategy version, definition and DNA digests, configuration, plugin code and signal policy. Preserve the plugin's evidence class and verified signal-batch identity. |
| Offline Service | [Source admission and screening](../../tools/strategy_service_offline/screening.py) and [pinned dependencies and receipts](../../tools/strategy_service_offline/common.py) | Bind the verified source export, warehouse provenance or gap-ledger pin, symbol, interval, half-open window and decision cutoff. Preserve unavailable inputs, refusals and distinct screening outcomes. |
| Factory | [Frozen manifest, protocol and replay](../../research_wp_r0/factory_exam.py) | Verify the adapter receipt, strategy and source pins, causal cutoff and Factory scope before accepting an evaluation. Keep the Factory's existing protocol, costs and attempt rules. |

The adapter receipt would bind the run ID, adapter version and code digest, source evidence digest, exact strategy identity, window, decision cutoff, plugin batch digest, and Offline Service result digest. Factory would resolve and verify those inputs against independently retained pins. A replay with the same inputs must preserve receipt identity. A mismatched version, source, scope or cutoff results in refusal.

The currently admitted plugin and Offline Service paths have test or diagnostic scope. A real-stored-data input contract needs separate review. Preserve retrospective non-PIT provenance, verify data availability at the decision cutoff and use the existing warehouse gap rules. An unavailable value stays unavailable. The adapter reuses the existing strategy and evaluation engines.

## Verification before implementation acceptance

Use synthetic contract fixtures for deterministic replay, pin substitution, missing or gapped data, late evidence and refusal of an ineligible Factory input. A separately authorized read-only historical run must establish the real stored-data handoff. Holdout stays at `1795392000000`, with `orders=0` and `trading_authority=NONE`.
