# AQL-HISTORICAL-AVAILABILITY-WITNESS-001

**Design proposal, not an operational approval.**

This proposal extends the [Cycle 3 BTC 15m design](cycle3-btc15m-design.md) for historical decision-time evidence. Holdout remains `1795392000000`, `orders=0`, and `trading_authority=NONE`. The detached retrospective export leaves `historical_known_at_ms=null` on every row. Those rows remain UNAVAILABLE for historical decision evaluation without a qualified, independently verified witness. A run with every decision input unavailable is a diagnostic result. Factory refuses evaluation and the manifest reports UNAVAILABLE, including counts, share and reasons. The diagnostic cannot produce PASS or COMPLETE.

## Repository investigation and evidence search order

This investigation reviewed tracked contracts and source on the Cycle 3 design head `956e9716488637db74d0013c3348c14d62558361`. It did not inspect retained owner-host logs, deployed databases, backups, private archives or external vendor evidence. The review found candidate record formats but established no qualifying witness population for the historical window. Local absence from the checkout does not establish that records were never captured.

| Priority | Candidate and investigation finding | Evidence required to qualify |
|---|---|---|
| 1 | **Original contemporaneous capture logs.** The repository has collector code with WebSocket and journal timing, including post-commit observation metrics. No original, independently anchored capture set covering the historical BTC 15m window was established during this review. [Collector](../../src/aql/collector/binance_collector.py#L8) | Locate the original raw messages, segment and clock evidence, retention inventory and contemporaneous independent checkpoints. Verify run, source and observation identity, and prove the relevant decision path could read the final data. |
| 2 | **Prior collection-system receipt or persistence logs.** The realtime feed records `received_ms` and hashes payloads. Its integration reader can check linked commit-return observations. The repository describes local lineage and provides a verification path, but code and self-sealed records alone do not establish historical custody, clock quality or coverage. [Feed ingestion](../../tools/realtime_market_feed/service.py#L284) · [Lineage readback](../../tools/realtime_market_feed/atlas_integration.py#L332) | Identify the actual recording deployment and dates. Retrieve original receipts, logs and clock records with independently retained anchors. Verify that the receipt or commit represents availability at the named consumer boundary. For minute-level evidence, bind every constituent and the finalized 15m projection before admitting the 15m input. |
| 3 | **External historical source.** The reviewed historical archive importer assigns its supplied `observed_ms` as stored availability. The detached projection exports this value as a retrospective observation lower bound and leaves historical knowledge unset. No independent external availability proof for the target observations was established. [Importer](../../src/aql/warehouse/engine.py#L82) · [Detached projection](../../research_wp_r0/aql_warehouse_research_export_v1.py#L69) | Verify the issuer, feed version, original bytes, publication or receipt semantics, clock evidence and independent temporal anchor. External publication qualifies only for a decision contract whose availability boundary that evidence actually proves. A market event timestamp or archive checksum alone cannot qualify. |

Before proposing a new producer or collector, an authorized evidence owner should inventory these sources in order. Record for each candidate the custodian, artifact identity, time and symbol coverage, recorder and schema versions, clock records, independent anchor and the reason for acceptance or refusal. Track verified coverage per observation. Stop the search for a given observation once adequate evidence has been verified. Unverified candidates do not override an available qualified witness. Where nothing qualifies, record the missing proof and preserve UNAVAILABLE. This proposal authorizes neither collection nor owner-host access.

## Witness record and custody

Each versioned witness binds one exact observation to one availability boundary. The canonical body is SHA-256 pinned. Encode UTC values as integer epoch milliseconds and record the original precision. Carry a canonical record digest in verification outputs. Keep the independent anchoring proof with the record.

| Field group | Required contract |
|---|---|
| Source and observation | Source identity and version, market, symbol, interval, candle key or event ID, observation digest, finality, and SHA-256 of the exact original message or data object. Bind the raw object and any transformation or ordered constituent list to the exact observation used by the strategy. |
| Times and boundary | `event_time`, attested `available_at`, the named consumer availability boundary and evidence supporting accessibility there. Record actual receipt time and commit or persist time when evidenced, with separate field semantics and explicit nulls for absent observations. A write attempt and a durable commit are distinct events. |
| Recorder | Recorder identity, deployment or run identity, code SHA-256, schema version and configuration digest where configuration affects timing or custody. |
| Clock | Clock session ID, time source and sync state, calibration evidence digest, measurement times, offset, drift, uncertainty and precision. Preserve UTC-to-monotonic mapping if recorded; monotonic values are meaningful only within their session. |
| Independent proof | Independently retained pin or signature, trust-root identity and version, and independently verifiable evidence of when the record or covering checkpoint was committed. Bind the exact witness digest or its inclusion proof to that checkpoint. |

A bare hash proves byte equality. A signature created later proves its signer attested bytes at signing, subject to key verification. Neither alone proves a record existed historically. Verify a contemporaneous independent anchor, such as a previously retained checkpoint from a separate custodian with verifiable time and inclusion. For hash chains, verify membership and required continuity against the independently retained checkpoint. Reject self-issued, backdated or unverifiable anchors. Retain original bytes create-only and prohibit post-hoc witness modification. A correction is a new, separately anchored record referencing the original. It cannot silently replace an earlier record or turn late evidence into earlier availability.

## Acceptance at the actual decision cutoff

1. Independently pin the strategy window, original input, decision cutoff, availability boundary, witness trust roots and clock policy before evaluation. Enforce existing Holdout checks. This design provides no Holdout access.
2. Validate the witness schema, recorder, source identity and version, observation identity, raw-byte digest, finality and all applicable lineage. Verify the anchor and trust scope. Require independent source proof for each admitted observation. Data identity cannot be established by matching only the timestamp, symbol or OHLCV.
3. Prove that the observation was accessible at the specified boundary. A receipt alone can support receipt-bound availability only when the decision contract admits that boundary. For a consumer reading committed data, require evidence of committed visibility. Reject clock session ambiguity, untrusted or stale calibration, discontinuity, invalid field ordering and unresolved conflict. Keep uncertainty explicit. Compute a conservative upper bound on the attested availability using clock offset, drift, precision and uncertainty. Admit only when this bound is at or before the actual pinned cutoff.
4. Never infer historical availability from candle open or close, event time, `observation_lower_bound_ms`, file metadata or present-day import time. A post-close receipt proves no availability before its verified bound. A late witness remains late for the original decision even when it is discovered later. If the uncertainty window straddles the cutoff, availability is unproven. Missing proof or a late observation yields UNAVAILABLE with a reason. Tampered, conflicting or substituted evidence is an integrity refusal with the cause retained.
5. Treat retrospectively discovered evidence separately from contemporaneous evidence. A previously captured original may be discovered after evaluation and independently verified under a new run identity. The original run and its UNAVAILABLE records remain intact.

## Adapter, Factory and classification

Keep the detached export immutable and `historical_known_at_ms=null`. A future approved verifier may produce a separate admitted-input receipt carrying the verified witness ID and pin, raw source digest, consumer boundary, attested time and conservative bound, actual cutoff, clock and anchor pins, reason and decision input identity. The adapter consumes the admission result, excludes unavailable inputs and warm-up or gap-affected inputs under Cycle 3 rules, and binds the verified set and exclusions into its deterministic receipt. The independent census uses admitted observations and its pinned market definition before strategy evaluation. Executed trades cannot establish completeness.

Factory obtains the export and witness trust pins through independent custody, reopens the original pinned evidence and recomputes each admission and cutoff comparison. It compares the resulting input identity, witness digests, clocks, exclusions and scope to the adapter receipt and refuses substitution or conflicting claims. Existing Factory costs, attempt rules and authority gates continue to apply. The manifest records decision counts, unavailable share and reason counts, witness source coverage and verification limitations. Where the opportunity count itself is unverified, report it as unavailable.

Ordinary detached archive data remains `RETROSPECTIVE_NON_PIT`. Verified historical availability is scoped to a specific observation, consumer boundary and decision, and does not prove forward admission or strategy performance. The approved live collector design may become a forward witness source if separately implemented, verified and authorized. Its availability evidence starts with actual capture. It cannot establish retroactive PIT for older data. The Forward Decision Receipt remains a separate boundary, and post-Holdout live evidence stays outside historical Cycle 3.

## Synthetic acceptance and refusal tests

| Fixture | Expected result |
|---|---|
| Exact source bytes and valid contemporaneous anchor with the conservative bound equal to cutoff | Admit that observation. Independent Factory replay reproduces the admission receipt. |
| Receipt after close but earlier than or at cutoff, with all boundary and clock evidence verified | Admit only for that actual cutoff and evidenced boundary. An earlier cutoff refuses the input. |
| Receipt or durable visibility after cutoff, including later recovery of an observation | UNAVAILABLE for the original decision with a late-evidence reason. |
| Uncertainty straddles cutoff, clock trust fails, or monotonic session changes without evidence | UNAVAILABLE with a clock or timing reason. Integrity refusal if the clock evidence was altered. |
| Missing witness, receipt at the wrong boundary, or only event time, close time, import time or observation lower bound | UNAVAILABLE. A wholly unavailable diagnostic produces a Factory evaluation refusal and no PASS or COMPLETE. |
| One-byte source change, wrong candle, market or source version, missing constituent, wrong cutoff or changed scope | REFUSE the mismatched evidence. A missing independent proof remains UNAVAILABLE. |
| Rehashed modified witness, newly signed historical assertion or missing independent anchor | REFUSE the asserted witness. Retain the original evidence and reason. |
| Adapter claims admission with an invalid or substituted witness pin, or Factory receives different independently pinned inputs | Factory refuses the handoff. |
| Replay identical originals, clock evidence and anchors | Identical semantic receipt and disposition counts. Preserve unique run metadata separately. |

## Retention and limitations

Retain original messages, receipt and persistence logs, clock evidence, witness records and corrections, key and trust-root history, checkpoints, inclusion proofs and verification outputs. Preserve source versions, policy and verifier hashes, pins and failure evidence independently of adapter output. Use create-only publication and verify backups by digest and readback. Record retention scope, custody transfers and any lost intervals. Keep evidence for failed, negative and UNAVAILABLE runs. Access to sensitive originals is bounded by source rights and approved storage scope.

The investigation establishes no coverage percentage or positive historical evaluation for the owner window. No claim is made about sources outside the reviewed repository or the future availability of qualifying custody evidence. Implementation, independent Audit review and any operational execution require separate authorization.
