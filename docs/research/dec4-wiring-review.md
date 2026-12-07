# ATLAS wiring review

Pinned main `997747467fa6a5f42bda6149cf6562b7d76ba5e9`, December 7, 2026.
CONNECTED identifies a code path crossed by a test. The tests cited here
use generated inputs unless a separate owner evidence record is verified.
SYNTHETIC-ONLY identifies a tested rehearsal with fixture authority.
WAIT identifies a guarded path with prerequisites. MISSING identifies
a handoff absent from the pinned main.

| Hop | Status | Code and test evidence | What the operation still needs |
| --- | --- | --- | --- |
| Public download → warehouse sections | CONNECTED | `tools/warehouse_nine.py::execute`, `gap_catalog.SECTION_COINS`, symbol-specific `HistoricalWarehouse`. `tests/test_warehouse_nine.py::test_eth_trial_then_failure_on_third_symbol_stops_and_resumes` exercises ordering and resume with fake publisher bytes. | Execute the authorized E: trial and validate publisher listing, checksums and retained receipts before full ETH and continuation. Only the existing nine acquisition symbols are enabled. |
| Warehouse → gap registry | CONNECTED | `gap_registry.publish/read`, `runner.run`; `tests/test_gap_registry.py::test_shortened_resealed_listing_cannot_replace_discovery_checkpoint` and `test_missing_committed_row_with_fully_resealed_ledger_refuses`. | Check actual per-coin coverage reports and retain discovery checkpoints. The live BTC census and native publisher responses remain unverified here. |
| Gap registry → research readers | CONNECTED | `HistoricalWarehouse.query`, `gap_research.research_sections`, `btc_pipeline_proof.read_slice`; `tests/test_gap_registry.py::test_mandatory_registry_overlap_and_no_fill` verifies strict refusal and segmented reads. | Choose pre-Holdout windows, review actual registered gaps, and keep strict readers on contiguous windows. |
| Reader → backtest | CONNECTED | `tools/btc_research_backtest.py::run/simulate`; `tests/test_btc_research_backtest.py::test_read_only_report_is_deterministic_and_refuses_holdout`. `warehouse_gap_research.py` produces segmented EMA decisions. | Use the separately reviewed alt simulation command for per-section entry and outcome metrics. The main BTC simulation is fixed to its admitted April–September 2023 scope. |
| FRED → market-state snapshots | CONNECTED | `btc_market_capture` invokes `btc_market_chunks.capture_days`; `btc_market_state.performance` builds decision-time snapshots. `tests/test_btc_market_state.py` exercises capture recovery, source provenance and availability from fixtures. | Opt into the keyless FRED launcher. Preserve actual availability dates. A new capture cannot enrich an earlier decision retroactively. |
| Backtest + snapshots → regime report | CONNECTED | `tools/btc_market_state.py::performance/main`; `tests/test_btc_market_state.py` exercises causal state joins. Existing runbook capture step stops at observation capture. | Add the runbook link with the backtest artifact and both output paths. Rebuild #395 for a native-ingestion-to-report test. Treat UNKNOWN and small-sample rows as report outcomes. |
| Causal market context → Core | MISSING | Core consumes pinned source observations via `tools/atlas_017_owner_one_shot.py::execute`. Regime-performance reports go to Lab for descriptive review. | Define the causal context interface with decision-time availability. Keep historical performance outcomes out of live Core inputs. |
| Core → Scanner → Factory | SYNTHETIC-ONLY | `tools/atlas_h_generic_secretary_bridge.py::deliver_generic_research_wait` and `tests/test_atlas_b_full_synthetic_secretary_e2e_v1.py` exercise the generated chain. `tools/realtime_market_feed/test_atlas_integration.py::test_core_scanner_and_factory_record_wait_without_running_strategy` exercises refusal on the forward lane. | Pin exact strategy versions, admit source and trust evidence, and verify real Factory outputs and exact signal identities for the intended experiment. |
| Factory → Lab / Shadow | SYNTHETIC-ONLY | `tools/atlas_shadow_cycle.py::evaluate/execute_attempt` and `tools/btc_frozen_plan.py::compare` provide reviewed evaluation paths. Frozen evaluation has fixture coverage in `tests/test_btc_frozen_plan.py`. | Rebuild #396 for Shadow CLI dispatch and #397 for the per-strategy Factory evidence handoff. Collect independent prospective evidence for any qualified lane. |
| Lab / Shadow → registered Paper | WAIT | `tools/atlas_paper_registration.py::verify_qualified_scope`; `atlas_paper_runner._registered`; `tests/paper_sim/test_atlas_paper_runner.py::test_registration_requires_existing_exact_receipt`. | Provide independently verified qualified Paper registration plus owner trust approval for the exact strategy and warehouse scope. Synthetic qualification cannot authorize warehouse replay. |
| Paper → events → retrospective outcome | SYNTHETIC-ONLY | `atlas_paper_runner._warehouse_bars/_events/_publish_events`, `DurablePositionJournal`; `test_signed_registration_and_restart_after_real_process_exit`. | With the gate intact, verify evidence for the intended strategy and perform bounded replay. A terminal open position remains open. #399 adds synthetic cross-component replay and report readback. |
| Secretary → price routing to open Paper positions | MISSING | Secretary's research bridge routes WAIT. Existing replay evaluates prices internally. `test_atlas_b_full_synthetic_secretary_e2e_v1.py` exercises the synthetic Secretary route. | Add a qualified, verified closed-price consumer that binds candles to admitted open positions, with deduplication, restart, gap and closure tests. |
| Paper / Secretary outcomes → notifications and outbox | MISSING | Main publishes replay results in `atlas_paper_runner._run`; its Paper fixture tests exercise journal and result creation. The offline outbox implementation is in #398. | Review the exact #399 report/readback handoff before connecting verified events to #398. Delivery needs its own explicit authorization and retry/idempotency tests. |
| Daily / realtime → outcome reconciliation | WAIT | `tools/realtime_market_feed/atlas_integration.py::reconcile_daily_bar/build_registry_proposal`; `test_daily_overlap_proposal_is_read_only_and_hash_pinned` exercises read-only proposals. | Admit exact live source evidence, join matched closes to Paper positions and reconcile their outcomes with a restart test. Registry proposals do not settle Paper positions. |

## Live Paper sequence

1. Verify the acquired warehouse and its per-coin registry.
2. Add Factory dispatch for the exact strategy version and its verified
   warehouse scope. Retain the real Factory result and strategy test evidence.
3. Use the existing independent qualification, signed registration and
   owner trust checks. Real prospective PIT/OOS evidence is still required.
4. Verify scope and clock evidence for the public WebSocket. Add the
   closed-candle route through Scanner to the qualified strategy.
5. Add durable entry and exit routing, journal readback, and restart
   reconciliation. Review #399 and #398 after their roles are decided.

The existing Paper runner rejects candles at or after Holdout. The proposed
December 5, 2026 live candles fall after that cutoff. The same runner
cannot execute the proposed live experiment under its current input
contract. Any distinct live Paper lane needs separate design and approval
that preserves the warehouse/research Holdout and the qualification gate.
The matrix records the missing route without implementing it.

#394 documents macro-source limitations and #401 records earlier BTC
pipeline evidence and audit defects. Both are documentation inputs. The
#395 rebuild adds the descriptive market-state join. Review #396 before
#397, which includes the Shadow bridge and the real-evidence handoff.
#399 provides synthetic wiring evidence. #398 provides the offline outbox.
Their roles in the live chain are pending the owner's decision.

### Owner decisions

- Which exact strategy versions, symbols, intervals and scopes should
  undergo independent qualification and owner trust approval?
- Which release, host, symbols, interval, operating window and expiry should
  the Binance public WebSocket Paper lane be authorized to use?
- Who verifies the continuous lane's clock evidence, and what age or drift
  triggers a stop?
- Should a separately scoped live-only lane be designed for review, with
  the existing Holdout and qualification controls preserved, or should
  December 5 stop after the authorized warehouse and research steps?

The review records the backend paths and their evidence. The live keyless
sources, owner E: runtime, exact registration package, and production outcome
delivery remain unverified. Holdout remains `1795392000000`, orders remain
`0`, and trading authority remains `NONE`.

## Separate forward-observed lane

AUDIT’s interpretation has owner design approval. Implementation and
testing stay synthetic until separate operational authorization. Holdout `1795392000000`
and the original reader guards apply to retrospective access exactly as
before. The forward lane has its own admission boundary and no call into
warehouse replay or protected historical payload I/O.

Start with #347's first-close handoff and forward custody. Admit observations
only through verified custody and the approved prospective start. Bind the
feed, dataset identity, access scope, E: storage and journal namespace to
that authorization. Reject historical imports, backfill relabelling and
pre-start events before payload access. Bind event time, receipt time and
effective availability to the evidence. Warm up only from eligible forward
observations. Retain separate synthetic, retrospective and forward evidence.

Use two authorizations. Prospective qualification observation may produce
independently verifiable evidence without Paper activation. Activation
requires the existing independently verified registration and owner's
exact-version, exact-scope approval. Pass Scanner's opportunity to the
registered decision callable. Use existing journal/accounting functions
for admitted positions and monitor open positions independently of Scanner
membership. Refuse unverified strategy activation. Keep overdue exits
pending through outages and close only from an eligible observed price.
Use journal readback as the Lab handoff. Orders remain zero and trading
authority remains NONE.

Saturday acquisition and offline research depend on their own audited
release, pins and evidence. They can proceed independently of the new
methodology and live-lane drafts.
## Integrated operating map for D1–D6

| Hop | Readiness | Producer → interface → consumer | Next implementation |
| --- | --- | --- | --- |
| 1. Acquisition | CONNECTED | `warehouse_nine.execute` → symbol receipts and sealed gap ledger → `gap_research.research_sections` | Run the existing E: commands with approved archive authority and retain actual coverage evidence. |
| 2. Factory backtest | PARTIAL | `research_sections` → verified contiguous bars → `btc_research_backtest.simulate`; `atlas_shadow_cycle.evaluate` → pinned native Factory request | Bind Discovery and the Definition/DNA profile to the exact Factory request and its warehouse lineage. #407 adds alt research. #410 adds historical paired dispatch. |
| 3. Strategy tests | PARTIAL | `tests/test_btc_frozen_plan.py` → synthetic paired evidence → Factory review | Retain per-version tests with the real Factory result, code and data pins. |
| 4. Qualification | OWNER-BLOCKED | Factory and independent evidence → `pit_oos_readiness.qualification` and signed scope → `atlas_paper_registration.verify_qualified_scope` | Use #411’s evidence handoff. Each exact Base or Shadow needs independent verification and owner trust. |
| 5. Live feed | PARTIAL | Public Binance candles → `tools/realtime_market_feed` observation and clock evidence → forward consumer | Pin feed scope and require verified freshness and clock evidence. Keep FRED, news, liquidity and volatility as separate context. |
| 6. Scanner | PARTIAL | Core observation → Scanner opportunity → registered strategy decides | Route common opportunity identities and record deliberate filters separately from missing deliveries. Keep monitoring subscriptions independent of Scanner eligibility. |
| 7. Live Paper entry | MISSING | Qualified decision → existing Paper position event contract → durable position journal | Add closed-observation admission and exact signed scope verification. The existing `atlas_paper_runner._events` rejects timestamps at or after Holdout and uses retrospective prices. |
| 8. Monitoring and Lab | MISSING | Eligible later observations → Secretary position routing → journal readback → Lab | Persist interruption and exit intent, restore active positions from journal, deduplicate, and close only with eligible observed prices. #399 offers a fixture pattern and #398 offers offline reporting ideas. |

Discovery precedes a hash-bound Definition and DNA profile with a holding
policy. Each Shadow is a copy with exact parent lineage and a separate
Factory and qualification run. Begin with one eligible BTC strategy and a
naturally occurring Paper trade. Add one qualified Shadow after verified
exit/readback. The design can compare Base with up to four children. If
there is no qualified strategy, wait or observe infrastructure without
activating Paper.

Freeze a causal closed-price classifier for R1 uptrend, R2 downtrend, R3
sideways and UNKNOWN. Classify both BTC market context and the traded
coin. Freeze thresholds only after owner approval. Per-coin regime is
the grouping key for the EDGE report. Macro/news missingness is
UNAVAILABLE. Keep each evidence class separate, and report sample and
coverage, Wilson win-rate interval, net expectancy, drawdown and monthly
returns with their accounting bases. The EDGE report does not qualify
or promote a strategy.

Any live-only lane must preserve the existing Holdout and qualification
contracts. Restart restores open positions from the same journal.
Feed loss or a failed clock check blocks affected decisions. An exit due
during interruption remains pending or unresolved until the declared
recovery policy admits an observation. Orders remain zero and trading
authority remains NONE.

The owner confirmed the design on December 4 at 20:12. The historical
Holdout remains sealed and unchanged. The separate Live Paper lane may only
admit newly observed data after a separately authorized start. This design
decision supplies no operating start, host activation or live run.

PR #406 is the combined document candidate. PR #413 remains held.

[Issue #420](https://github.com/scannercrypto0-gif/super-kumo-v8/issues/420)
records the owner's forward-lane design confirmation. Operational start,
activation and execution require separate authorization.


## December 7 reconciliation

The original December 4 matrix was reviewed against
`da6edea0c9793a474fa70f9b830a1d66b1eda374`. The matrix and its proposed
actions are retained as that review's record. The updates below supersede
its status and next-action notes where main has since changed.

- **Warehouse acquisition and registry.** #422–#425 updated legacy ETH
  rejection and adoption evidence and separately authorized scoped
  archive listing. [#426](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/426)
  added native anomaly evidence and protected existing shards on the anomaly
  path while preserving normal healthy imports. These changes affect
  acquisition and research coverage checks. This reconciliation used
  repository evidence and did not run acquisition or access the warehouse.
- **Research and runbook.** [#418](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/418)
  added the [alt EMA command](alt-ema-research.md), pinned-runtime
  checks, and the [market-state handoff](btc-market-state.md) to the
  [Saturday runbook](saturday-runbook.md). #421 clarified the runbook's
  summary statuses and pin setup. The matrix's runbook-link action is
  complete in code and documentation. Its separate integration and
  operational evidence requirements still apply.
- **Watchdog evidence.** [#427](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/427)
  added the distinction between MCP snapshot freshness and aggregate lane
  health. It supplies no owner-host acceptance or live-operation evidence.
- **Position evidence → Lab.** [#428](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/428)
  merged at this pin. The [read-only coverage check](../../src/aql/observation/position_evidence_coverage.py)
  reports availability and reasons for marked portfolio returns, exposure,
  and opportunity coverage against the caller-supplied census. It
  distinguishes matched empty evidence from missing inputs. It checks
  consistency with supplied pins and evidence. Independent source
  authentication, proof of census completeness, and metric computation
  are outside its scope. Its [tests](../../tests/test_position_evidence_coverage.py)
  use synthetic inputs.
- **EDGE and forward custody.** [#417](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/417)
  and [#419](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/419)
  were verified open and draft. The coverage check on main does not ship
  their EDGE metrics, activate the forward lane, or change any required
  independent evidence.

Synthetic fixtures, original publisher or journal evidence, and live forward
evidence remain distinct. Holdout remains `1795392000000`, orders remain
`0`, and trading authority remains `NONE`.
