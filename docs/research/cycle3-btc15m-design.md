# AQL-CYCLE-3-BTC15M-DESIGN-001

**Design proposal, not an operational approval.** AUDIT r185 gave a conditional GO for design. Cycle 3 execution and historical runs await authorization.

Operational reference `97c9f3bc`. Documentation base `166c6b05`. Holdout `1795392000000`, `orders=0`, `trading_authority=NONE`.

## Scope and evidence

Cycle 3 evaluates versioned system strategies on verified historical BTCUSDT spot 15m data through the offline scanner path. It combines the [offline adapter design](offline-adapter-design.md) from #438 with the [independent census design](opportunity-census-design.md) from #439 and the Cycle 2 corrections below.

Historical Research measures strategy behavior on the admitted historical input. Opportunity Completeness checks the independently defined opportunity population and its dispositions. Live Market Observation records live market evidence without execution decisions. Each track has its own acceptance evidence. Success in any one track proves nothing about acceptance in the other two.

## Adapter and Factory contract

Use one version-pinned adapter across the existing Strategy Plugin, Offline Service and Factory. Reuse their engines and contracts. Freeze the BTCUSDT 15m source identity and version, verified input digest, half-open UTC window wholly below Holdout, and decision cutoff. Bind the adapter version and code digest, run identity and Offline Service result digest in its receipt.

The receipt independently binds strategy version, Definition digest, DNA digest, configuration digest, plugin code digest, signal policy and plugin batch digest. Canonically encode the pinned identity inputs and derive a run identity from them. A configuration or Definition change yields a different run identity. Keep the unique manifest run ID and actual UTC execution times as run metadata. Deterministic replay of the same pinned inputs must reproduce the evaluation receipt even when execution timestamps differ.

Every value entering evaluation carries `event_time`, actual `available_at`, `decision_cutoff`, source identity and version, and a completeness state. A value is eligible only if `available_at <= decision_cutoff`. An unavailable value remains unavailable for that decision, including when evidence arrives later. Preserve missing inputs and gap effects. Retrospective non-PIT data retains that classification. A historical event timestamp or reproducible replay does not prove that the original decision maker had the value at the time. True PIT claims require independent availability evidence.

Factory verifies the receipt against independently retained pins and the underlying source, strategy, cutoff, and scope evidence. Adapter assertions alone carry no acceptance authority. Existing Factory protocol, costs and attempt rules apply unchanged.

## Cycle 2 corrections

Log proven source obstacles with their affected scope, evidence and reason. Use `PARKED` for an isolated scope held aside and `DEFERRED_SOURCE` for an acquisition deferral. Continue only within remaining permitted scope and preserve the affected scope as incomplete. Evidence corruption, fingerprint mismatch and scope violation require STOP or REFUSE before evaluation continues. They are integrity refusals.

Record market regime for every run as result context, together with volatility, trend and liquidity context. Missing regime context stays unavailable. In this design the descriptive regime tag changes only recorded result context. It does not redefine the opportunity population or the source or strategy identities.

## Independent census

**Producer.** Pin the Opportunity Definition before the run and bind it to the source, BTCUSDT spot 15m scope, window, cutoff rules and exact strategy version being reconciled. An opportunity is each decision point on an admitted, source-confirmed finalized 15m candle that qualifies under the pinned, strategy-independent market and availability rules. The definition specifies the decision grid, gap and unavailable-input handling, and eligible directions. A decision point may contribute more than one opportunity only when distinct directions or rules create distinct identities under that definition. Strategy signals, filters and results do not enter population construction.

Derive stable opportunity IDs from the definition digest, verified observation and candle or event identity, decision point and any distinct direction or rule. Order IDs canonically, commit the total count and set digest, and seal the original Producer receipt with its pinned run and input identity. Retain that receipt independently of Consumer outputs. Run the census commitment before applying strategy filters.

**Consumer / Verifier.** Verify the Producer receipt, scope, count, IDs and digest independently. Reconcile every ID against delivery and decision evidence and report coverage against the Producer count. The Consumer has no authority to add missing opportunities or omit inconvenient ones. A zero-population result requires an independently verified receipt that proves a zero count. Missing or unverified census evidence leaves completeness unverified. Executed trades do not establish the denominator.

| Disposition | Required evidence or outcome |
|---|---|
| ACCEPTED | Delivered and processed |
| REJECTED | Rejected with a recorded reason |
| DEFERRED | Deferred due to a proven obstacle |
| UNRESOLVED | Evidence is insufficient to establish a disposition |
| DUPLICATE | Repeated identity fails verification |
| EXTRA | Identity absent from census fails verification |

Forward Decision Receipt is deferred. Historical receipts cannot prove forward admission. Nine/MCP visibility preserves separate Nine and Legacy History evidence and sits outside the Cycle 3 research qualification and acceptance gate.

## Required acceptance tests before any historical run

| Test | Required outcome |
|---|---|
| Deterministic replay | Same pinned inputs reproduce the same receipt |
| Pin substitution | REFUSE |
| Strategy configuration or Definition substitution | Run identity changes and old receipt is refused |
| Missing data | UNAVAILABLE, never zero |
| Gapped data | Gap and its effect on eligible decisions remain visible |
| Late evidence | Refused for the earlier decision |
| Wrong cutoff | REFUSE |
| Wrong Factory scope | REFUSE |
| Proven source obstacle | PARKED or DEFERRED_SOURCE with only allowed scope continuing |
| Corrupted evidence, fingerprint mismatch or scope violation | STOP or REFUSE |
| Market-regime context change | Source and strategy identities stay equal. Only recorded result context changes |
| Independent population with rejected or deferred members | Coverage retains every census ID |
| Duplicate, extra or missing disposition | Duplicate and extra fail verification. Missing evidence stays UNRESOLVED |
| Empty census | Accepted only with independent zero-population proof |

## Mandatory research run manifest

Every research run emits an aggregable `research_run_manifest` with a unique run ID, schema version, and UTC start and end. Preserve negative, failed and interrupted results and their available evidence. Never delete a run because its outcome was unfavorable.

| Group | Fields |
|---|---|
| Test conditions | Strategy, version, parameters, interval |
| Market conditions | Regime, volatility, trend, liquidity context |
| Data conditions | Source, window, completeness, gaps |
| Execution conditions | Code digest, configuration digest, runtime |
| Results | Opportunities, accepted, rejected, deferred |
| Performance, where qualified | Returns, costs, drawdown |
| Evidence | Receipt, manifest, SHA-256 |
| Limitations | Missing inputs, unavailable evidence, exclusions |

Support aggregation by strategy, market and period. Report inapplicable fields and unavailable evidence explicitly. A computed indicator or observed opportunity does not constitute a successful strategy result.

## Approval sequence

| Stage | Responsible party | Evidence required before moving on |
|---|---|---|
| Design review | Independent AUDIT | Separate GO on each final GitHub design |
| Final draft | Codex | Address the design findings and provide the final text for review |
| Design approval | Owner | Explicit approval of the reviewed design |
| Implementation | Codex | Authorized implementation order |
| Implementation review | Independent AUDIT | Exact implementation head, tests and evidence reviewed |
| Owner-PC operation | Owner | Separate authorization for the specific run |

The two design packages can be reviewed independently. Implementation and acceptance remain a later package awaiting approval. Passing CI grants no operational permission. Merging design documents records the proposals and grants no implementation or execution authority.
