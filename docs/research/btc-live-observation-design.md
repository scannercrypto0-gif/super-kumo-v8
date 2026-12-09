# AQL-BTC-LIVE-OBSERVATION-001

**Design proposal, not an operational approval.** AUDIT r185 calls for a separate live observation design. Live execution awaits authorization.

Operational reference `97c9f3bc`. Documentation base `166c6b05`. Holdout `1795392000000`, `orders=0`, `trading_authority=NONE`.

## Scope and evidence

V1 would observe BTCUSDT spot through Binance Public WebSocket at a 15m base interval. Use aggregate trades for available trade IDs and trade activity, and 15m kline updates for candle state and source-confirmed finality. Pin stream and schema versions, EMA, RSI and ATR definitions, initialization, warm-up and market regime rules before implementation and acceptance. Compute indicators and regime per eligible window from source-confirmed candles with versioned rules. Mark unavailable or gap-affected results explicitly.

Public observation is read-only at the exchange, with no API keys, private API calls, orders, trading, historical warehouse modifications or direct output into trade signals. Spot-derived indicators do not automatically represent futures prices or order-book data.

Historical Research, Opportunity Completeness and Live Market Observation use independent acceptance evidence. Live capture success establishes neither historical strategy validity nor completeness of the Cycle 3 opportunity census. Historical replay and coverage evidence cannot establish live observation validity or forward admission.

## Retention and custody

| Layer | Format and custody |
|---|---|
| Raw immutable capture | Zstandard-compressed NDJSON with original WebSocket message text and receipt metadata. Log connect, disconnect and reconnect events. Preserve arrival order and the original messages in finalized segments. |
| Normalized analytical data | Parquet with UTC timestamps and unified versioned columns for normalized events, finalized candles, indicators and regime by window. Bind derived rows to raw identities and the versioned normalization and indicator computation. |

Retain both layers as distinct evidence. Raw capture is never replaced by normalized output. Every file carries a bound manifest with run ID, source identity, symbol and interval, UTC capture start and end, schema version, code digest, file SHA-256, record count, gap count, clock quality and completion status. Pin indicator and regime configuration and bind derived manifests to their raw inputs. Close and verify file bytes before marking a segment complete. On restart, verify the last manifest and append a new segment while preserving prior evidence. Mark any interrupted segment or uncertain interval explicitly.

Proposed, unapproved location `E:\ATLAS\LiveObservations\BTCUSDT\`, separate from `E:\ATLAS\DataWarehouse`. Use date partitions in each directory.

| Directory | Date partition |
|---|---|
| `raw/` | `YYYY/MM/DD/` |
| `normalized/` | `YYYY/MM/DD/` |
| `indicators/` | `YYYY/MM/DD/` |
| `manifests/` | `YYYY/MM/DD/` |
| `gaps/` | `YYYY/MM/DD/` |
| `runs/` | `YYYY/MM/DD/` |
| `logs/` | `YYYY/MM/DD/` |

Define retention, independent backup and restore requirements, maximum space, disk reserve and resource limits before implementation. Preserve all run evidence without automatic deletion. Require an exclusive collector lock on the approved destination, tied to collector and run identity. Reject concurrent collectors on that path, including when ownership cannot be verified.

## Clock and finality

| Field | Meaning |
|---|---|
| `exchange_event_time` | Event time explicitly reported by the source |
| `exchange_transaction_time` | Source transaction time when provided |
| `local_receive_utc` | Wall-clock UTC when the host receives the message |
| `local_receive_monotonic` | Local monotonic receipt reading within the identified clock session |
| `processing_time_utc` | UTC processing time |

Synchronize Windows to a trusted time source, measure clock offset and drift, and record measurement evidence and NTP state. Freeze admissible bounds and measurement cadence before implementation. Do not infer missing event or transaction times from receipt. Retain late and out-of-order messages with their original arrival metadata and late or out-of-order classification. Any event-time sorting is a derived view. A 15m candle remains incomplete until the source confirms close.

## Gaps and stop rules

Detect and record a disconnect immediately. Open a gap record with the affected stream and start time, then record its end when known. Use source trade or event IDs where available to detect losses and duplicates within the appropriate stream, and check the expected sequence of finalized 15m candles. Keep duplicate evidence while excluding duplicates from counts and calculations. Preserve unresolved gaps and their effects on indicator windows. There is no synthetic fill and no Complete status with unresolved gaps. Reconnect resumes capture and proves no recovery of missing data. REST reconciliation is a separate later phase requiring a defined source and reconciliation evidence.

| Condition | Required action |
|---|---|
| WebSocket disconnect | Log the gap and reconnect within a predefined bounded budget |
| Repeated reconnect failures | STOP |
| Clock offset or drift outside bounds or clock validity unproven | STOP with INVALID CLOCK |
| Disk reserve low | STOP before exhaustion |
| Write failure | STOP and retain available evidence |
| Unknown schema change | QUARANTINE scoped raw evidence, then STOP |
| Sequence inconsistency | Record GAP and withhold completeness |
| Duplicate event | Deduplicate analytically and retain duplicate evidence |
| Resource ceiling reached | STOP |
| Private API or other unauthorized access required | STOP |

## Required acceptance tests before any live run

| Test | Required outcome |
|---|---|
| Connect, disconnect and reconnect | Preserve events and gap bounds; reconnect leaves the gap unresolved |
| Duplicate and out-of-order messages | Preserve raw messages and arrival metadata; prevent double counting |
| Trade-ID gaps and missing candles | Detect and preserve gaps without synthetic filling |
| Incomplete candle | Withhold final status and finalized indicators until source-confirmed close |
| Clock skew or drift | Record invalid clock evidence and stop |
| Disk write failure and full disk | Stop, preserve evidence and withhold successful closure |
| Restart with manifest resume | Verify prior manifest, retain old bytes and continue with a new segment |
| Raw versus normalized consistency | Verify lineage, counts and the defined treatment of exceptions and duplicates |
| Indicator recomputation from raw | Identical results under the same pins, including gap and regime flags |
| API and order boundary | Demonstrate public stream only, no trading API and zero orders |
| Historical warehouse isolation | Prove that the historical warehouse is untouched |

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
