# Research evolution · Track 3

Base: bfbe076c89df7a5c1075f28cc93f121da36be5e4. Owner order: #202/7254191428.
Integration owns recurring operation and runtime freshness under Track 2.

| Capability | Existing path and scope | Track 3 delta |
| --- | --- | --- |
| Source time and rights | src/aql/archive/source_view.py, source_registry.py | Preserve cutoff and provenance; external feeds are deferred. |
| Scanner context | src/aql/archive/scanner_view.py | Existing MONITOR_ONLY readback is fixture-scoped. This slice attaches context to already sealed decisions. |
| Outcomes and persistence | tools/atlas_017_research.py, research_wp_r0/aql_factory_h_research_package_v1.py, attempt_ledger.py | Read existing sealed Factory package. Write a separate immutable research readback using the existing publication helper. |
| Discoverer | src/aql/archive/discoverer_view.py, tools/atlas_017_discoverer_review.py | Separate exploratory comparison precedent. Native F4 admission remains evidence-gated. |
| Promotion and sealed test | tools/pit_oos_readiness/promotion.py | Existing qualification and Holdout boundaries apply. |

## First slice

The versioned BTC close-trend policy compares the last two contiguous finalized 15-minute closes available by each decision cutoff. The fixture clock uses the native observation lower bound; market close alone cannot establish entitlement to the observation. Neither this readback nor later context can rewrite the Scanner decision or execution model. A retrospective export first observed after the decision yields UNKNOWN for that decision. The generated integration fixture exercises this denial against actual persisted Factory records. A separate generated test exercises UP, future observation, stale context and missing contiguous candles.

The artifact retains each decision and execution state, and joins modeled or unknown outcomes using their next-open entry identity. Context status is attached even for no-signal, missing or refused decisions. Source query, Factory package, strategy, cost and context policy are pinned. Replaying the same sealed parents yields identical bytes at the same destination; conflicting bytes are refused. A bounded catalog takes explicitly pinned per-experiment records, deduplicates by source, window, query, strategy, config, costs and context version, and writes a new immutable snapshot. It retains signal, execution and outcome counts including unknowns. The generated test indexes two native Factory runs with different costs, replays an input without a duplicate and rejects a wrong pin. The catalog also reads explicitly pinned Factory AttemptLedger snapshots, retaining failed and invalid attempts with their input/strategy and transition digests even when no result exists. Stale checkpoints and conflicting identities are refused. Attempts and result records remain independently identified unless an authoritative link exists. No replacement scheduler, warehouse, result database, strategy evaluator or feature service.

The fixed research question compares modeled net returns in UP and DOWN contexts, with DOWN as the benchmark and existing cost policy preserved. A minimum ten outcomes per arm is a proposed screening floor, with any inferential threshold and multiplicity adjustment requiring freeze before a future evaluation. The output currently reports counts by context and outcome status and marks the hypothesis PROPOSED_UNTESTED. Any later BASE/SHADOW comparison keeps the same eligible population and previously frozen parameters.

## Next gates

| Phase | Prerequisite | Measurable exit |
| --- | --- | --- |
| Original BTC context | Separately approved retained source, rights/reference, decision clocks, independently pinned query and custodian | One original cohort with exact decision/outcome joins, explicit UNKNOWNs, unchanged source/package bytes and independently checked persistence. |
| Cumulative catalog | Existing Factory attempt ledger integration and Track 2 ownership agreement | The generated catalog already indexes two distinct experiment identities with idempotent replay. Generated acceptance includes FAILED and INVALID attempts without a result, duplicate checkpoint suppression, and stale-checkpoint refusal. Original-host adoption remains due. |
| Discoverer watch | Approved BTC, PAXG and point-in-time alt membership; frozen ranking horizon, liquidity admission and sector mapping | Verify gain/loss/no-event census, omissions, revisions and ranked-universe replay; F4 independently binds source and policy before genuine nomination. |
| Wider context | Register each key's provenance, source-use rights, quota, availability and retention before acquiring anything | Pinned positive and stale/missing/leakage/revision tests per source. BTC trend is the sole implemented key. Alt/sector, PAXG, USD, rates, equities, gold/silver, news and realized-price evidence each require their own review. PAXG and spot gold remain separate series. |
| Modeling, fusion, portfolio and Paper | #278/#279/#280 phase prerequisites and independent acceptance | Separate preregistration, verified eligible cohort, uncertainty/multiplicity and promotion review for each phase. |

No original data or external adapter is included in this change. Scientific acceptance and live operation require their own evidence.

## Scoped Audit correction — 29 November 2026

Review #134/7254742302 identified incompatible terminal histories across
individually valid native AttemptLedgers. A shared family/candidate now requires
identical ordered event commitments or a compatible prefix; otherwise the
catalog refuses with EVOLUTION_ATTEMPT_HISTORY_CONFLICT before publication.
This preserves one observed native-valid history rather than inventing a union
of terminal states. Duplicate histories and shorter compatible prefixes retain
deterministic replay in either input order. Existing checkpoint, identity,
context timing, UNKNOWN and source/rights gates remain unchanged. Generated
regressions cover conflicting first terminals, divergence after PENDING,
FAILED versus ABANDONED, unchanged retained output on rejection, and compatible
prefix/identical-ledger replay. No native ledger migration or original run.

The release candidate incorporates current main137c778b (merged #341) without
rewriting the former c91b5146 approval/evidence. Current-tree CI and refreshed
exact-head approval are required; operational #340 evidence remains separate.
