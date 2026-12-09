# AQL-SYSTEM-INTEGRATION-TEST-001

**Design proposal, not an operational approval.** AUDIT r187 gave GO for design. The r188 conditions are binding for implementation review.

This draft is stacked on [Cycle 3 design #442](cycle3-btc15m-design.md) at `956e9716488637db74d0013c3348c14d62558361`. The rehearsal tests whether independently verified evidence passes correctly from the Warehouse through the Census Producer, Offline Adapter and Strategy Plugin, independent Factory verifier, Census Verifier and Research Run Manifest. Acceptance establishes engineering integration and reproducible research evidence. Scientific strategy acceptance and trading authority require separate evidence and remain outside the rehearsal.

Holdout `1795392000000`, `orders=0`, `trading_authority=NONE`. Live Collector and Forward Evaluation are outside scope. This design order prohibits code implementation, operational file changes, running scripts, access to or mutation of the owner's warehouse, changing Holdout, orders or trading authority, and weakening any existing gate.

## Snapshot Isolation

Before the rehearsal, the owner or an approved export path prepares an independent, read-only Snapshot containing the warehouse-derived evidence needed for the frozen window and its declared warm-up. The Export Manifest binds the source identity, window, coverage and current gap-ledger evidence to the Snapshot and its pinned SHA-256. The Snapshot lives in an approved isolated test location outside the original Warehouse. The rehearsal never opens or modifies the original Warehouse databases.

Stage 0 verifies the Snapshot identity, resolved location, Export Manifest and SHA-256 against independently retained pins. Stage 1 reads only the approved Snapshot. A missing Snapshot or fingerprint mismatch is a STOP, with no fallback to the original Warehouse. Stage 6 proves the original Warehouse is unchanged using independently supplied, comparable before-and-after integrity attestations bound to the same source identity. The rehearsal verifies those attestations without opening the original databases. Missing or mismatched attestations block completion.

## Frozen scope and timing

- Use BTCUSDT spot 15m for one fixed, continuous 30-day UTC window `[T0,T1)`, both boundaries at 00:00 UTC and `T1 < 1795392000000`. Expect 2,880 base intervals. This duration exercises handoffs, variations in market context and coverage across a meaningful window. The count proves neither an equal opportunity population nor strategy validity.
- Stage 1 verifies the proposed window and its history before the final dates are confirmed. Freeze the exact window and cutoff before evaluation and census commitment. A gap is recorded, with STOP or UNAVAILABLE according to the existing contract. Do not automatically select a replacement window or fill any gap. Declare warm-up separately before the run from the longest required strategy or indicator lookback. Exclude warm-up observations from the evaluated population.
- Freeze one strategy ID, version, Definition SHA-256, DNA SHA-256, configuration SHA-256, plugin code SHA-256, signal policy, decision cutoff schedule and source and scope pins. Any change requires a new run. Pin the market regime methodology, version and policy before the run and record the resulting context. Reclassification after seeing results is prohibited.
- The eligible decision occurs at the pinned decision point after verified availability of a source-confirmed closed candle. A scheduled cutoff before actual availability makes the input UNAVAILABLE for that decision. Establish close from the verified 15m candle identity, grid and source finality, and establish availability from admitted evidence. Neither inferred arrival from close nor later data may backdate availability. The Producer uses independently defined market and availability rules on finalized in-window candles. Incomplete candles and gap-affected decision points follow the pinned exclusion rules with retained reasons. Historical non-PIT availability keeps its provenance and supplies no historical PIT or forward admission proof.

## Stage commands and schemas

V1 uses one manually invoked command and one independently identifiable, SHA-256-pinned command artifact per stage. The identifiers below name proposed commands and define their contracts. Each receives a pinned run plan and the preceding successful receipt with its independent digest. Treat Stage 1.5 as a distinct stage. No automatic orchestrator or retries. A later orchestrator could reuse these contracts after the first accepted rehearsal. Log full output for each stage into isolated staging and verify predecessor success before proceeding.

| Stage and command ID | Additional input schema | Output schema and gate |
|---|---|---|
| 0 `attest-environment` | Expected device, repo and Snapshot path identities, pinned Export Manifest and Snapshot SHA-256, operational HEAD and runtime requirements | Environment attestation with verified device and resolved path identities, Snapshot identity and location, HEAD, clean worktree, Python 3.11+, disk reserve and all safety constants. Read-only checks. Any mismatch stops. |
| 1 `verify-data-window` | Approved read-only Snapshot, BTCUSDT spot, interval, proposed UTC window, independent source and ledger pins | Data-gate receipt with full-window coverage proof, expected and observed interval identities, sealed fingerprints, verified current gap-ledger pin, warm-up coverage, gaps and UNAVAILABLE inputs. Read only the approved Snapshot. Seal the confirmed evaluation scope before moving on. |
| 1.5 `commit-opportunity-census` | Stage 1 receipt, independent Opportunity Definition pin, admitted candle and availability evidence | Producer receipt with ordered stable opportunity IDs, observation bindings, total count and population digest. Commit and independently retain it before strategy evaluation. Strategy version may label the run for later reconciliation. Strategy identity cannot shape the population, and the Producer cannot read strategy signals, parameters or results. |
| 2 `run-offline-adapter` | Sealed census receipt, frozen strategy and source evidence, cutoff and regime pins | One causal strategy evaluation with the versioned adapter receipt, result digest and delivery or decision evidence. Record obstacle, gap and market context. |
| 3 `verify-factory` | Adapter receipt, original source evidence carried by the approved Snapshot and independent pin store | Factory ACCEPT or REFUSE receipt with independently reverified source, strategy, cutoff and scope pins. Read the independent store even if the adapter receipt verifies. Refuse any pin change, including a validly signed receipt for a different strategy. Factory protocol, costs and attempt rules remain binding. |
| 4 `reconcile-census` | Original Producer receipt, Factory ACCEPT and delivery and decision evidence | Reconciliation receipt with every opportunity ID, disposition, reason and evidence link, counts and coverage state. ACCEPTED, REJECTED, DEFERRED and UNRESOLVED are distinct. DUPLICATE or EXTRA fails verification. Record the exact missing proof for every UNRESOLVED. While any are unresolved, coverage is PARTIAL if the population is verified, otherwise UNVERIFIED. No full PASS or COMPLETE. |
| 5 `complete-research-manifest` | Verified receipts, full stage logs, result evidence and limitations | Sealed aggregable `research_run_manifest` and evidence index linked to all prior stages. Manifest completion remains staged pending Stage 6. |
| 6 `verify-final-integrity` | Staged manifest, expected inventory, initial fingerprints, original Warehouse integrity attestations and all receipts | Read-only verdict rechecking chain, sealed files, safety constants, clean checkout and unchanged original Warehouse through independent attestations. Inspect expected versus actual files in staging and protected scopes and refuse unexpected files. A separate completion receipt may be published after the read-only verdict verifies and every gate passes. |

## Evidence schemas and custody

Use one `integration_run_id` across the chain and a distinct `stage_id` for each stage. Each versioned canonical receipt binds both IDs, stage command ID and artifact digest, previous receipt SHA-256 (null at Stage 0), UTC start/end, input and output evidence digests, full output log digest, status, reason and limitations, and the safety constants. An independent pin store retains approved input, command and acceptance pins, including the original Census Producer receipt. Recompute canonical SHA-256 on read and refuse missing or mismatched linkage.

Use an isolated Run Staging Directory per run, outside protected or historical store paths. Each stage writes only its allocated temporary outputs and complete log. Retain per-stage logs and receipts, a central run manifest, failure and limitation records, and an index linking results to original evidence. Preserve failed and interrupted evidence and identify it in a separate failure area. No partial accepted publication, automatic deletion or rollback that erases evidence. A completion receipt binds the run ID, final integrity receipt, manifest digest and ordered stage receipt digests after all gates pass. Staged and failed runs never appear as complete.

The `research_run_manifest` has schema version, unique run ID, UTC start/end, stage evidence index and strategy, version, parameters and interval. It records market regime, volatility, trend and liquidity context; data source, window, completeness and gaps; execution code digest, configuration digest and runtime; opportunities, accepted, rejected and deferred counts; returns, costs and drawdown where qualified; receipt, manifest and SHA-256 evidence; and limitations, including missing inputs, unavailable evidence and exclusions. Aggregate by strategy, market and period. Retain negative and failed results. A computed indicator or observed opportunity does not constitute a successful strategy result.

## Stop and failure classification

| Condition | Required outcome |
|---|---|
| Missing or invalid predecessor, wrong identity or cutoff, evidence corruption, fingerprint mismatch or scope violation | STOP or REFUSE, preserve failure evidence and prevent downstream acceptance |
| Missing input, gap, or late availability | UNAVAILABLE at the decision, retain evidence and stop if the stage requires the missing input |
| Proven source obstacle | PARKED or DEFERRED_SOURCE with a reason; continuation only inside permitted unaffected scope under Cycle 3 rules |
| Factory rejects an otherwise valid positive receipt | Positive rehearsal fails even if refusal was properly documented |
| Duplicate or extra opportunity ID | Fail reconciliation |
| Unresolved opportunity | Preserve specific reason and missing-proof evidence; PARTIAL or UNVERIFIED, no full acceptance |
| Failure between stages, unexpected writes, safety drift or incomplete final check | Stop, retain isolated evidence and withhold completion receipt |

## Test and acceptance matrix

| Class | Required proof |
|---|---|
| Positive integration | Sealed source and gap evidence verify, Adapter produces a reproducible receipt, and Factory accepts it independently. Producer commits independently of strategy outputs, Verifier reconciles without DUPLICATE, EXTRA or UNRESOLVED, and manifest and final safety gates pass. |
| Causality and reproducibility | Recompute from the same fixed evidence and pins without mutable external state. Preserve unavailable inputs and exclude evidence arriving after the cutoff. Reproduce canonical results and evidence identity. |
| Negative synthetic contract drills | Pin substitution, wrong cutoff, wrong Factory scope and corrupted evidence cause refusal. Missing data stays UNAVAILABLE. Duplicate and extra IDs fail. A validly signed or sealed receipt for a different strategy is refused. |
| Negative synthetic failure isolation | Inject failure after Stage 3 and before Stage 4. Retain logs, staged evidence and the failure record. Stage 4 has no acceptance and the run has no completion receipt. |
| Safety | Verify source integrity and expected files, Warehouse untouched, unchanged Holdout, zero orders and no trading authority. |

Use isolated synthetic fixtures for every negative drill. A drill cannot read the real store or change a production file, receipt or pointer. Negative refusal evidence cannot substitute for positive Factory acceptance.

## Approval and readiness

Independent AUDIT reviews this final GitHub design. The owner then explicitly approves the design and issues a separate implementation order. Codex implementation requires independent review of the exact implementation head, tests and evidence. Before any owner-PC execution, obtain separate explicit owner authorization identifying the reviewed operational head and commands, device and paths, frozen strategy, window, cutoff and regime policy, and the approved evidence destination. Passing CI and merging documentation grant no execution authority.

The r187 readiness record requires the Nine backfill final report and independent review, fresh `verify_nine_resume current=True` evidence at the chosen operational head, reviewed Cycle 3 implementation, explicit owner implementation approval and completed strategy/window/cutoff freeze. Treat these as independent prerequisites whose current evidence must be verified at approval. Live collection remains outside this rehearsal.
