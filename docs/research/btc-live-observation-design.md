# AQL-BTC-LIVE-OBSERVATION-001

**Design proposal, not an operational approval.** AUDIT r185 calls for a separate live observation design. Live execution awaits authorization.

Operational reference `97c9f3bc`. Documentation base `166c6b05`. Holdout `1795392000000`, `orders=0`, `trading_authority=NONE`.

## Scope and evidence

V1 would observe BTCUSDT spot through Binance Public WebSocket at a 15m base interval. Use aggregate trades for available trade IDs and trade activity, and 15m kline updates for candle state and source-confirmed finality. Pin stream and schema versions, EMA, RSI and ATR definitions, initialization, warm-up and market regime rules before implementation and acceptance. Compute indicators and regime per eligible window from source-confirmed candles with versioned rules. Mark unavailable or gap-affected results explicitly.

Public observation is read-only at the exchange, with no API keys, private API calls, orders, trading, historical warehouse modifications or direct output into trade signals. Spot-derived indicators do not automatically represent futures prices or order-book data.

Historical Research, Opportunity Completeness and Live Market Observation use independent acceptance evidence. Live capture success establishes neither historical strategy validity nor completeness of the Cycle 3 opportunity census. Historical replay and coverage evidence cannot establish live observation validity or forward admission.

## Binance Spot WebSocket contract

Pin one approved combined URL. The proposed endpoint is `wss://data-stream.binance.vision/stream?streams=btcusdt@aggTrade/btcusdt@kline_15m`, the public market-data-only host. Documented public Spot alternatives are `wss://stream.binance.com:443/stream?streams=btcusdt@aggTrade/btcusdt@kline_15m` and the same URL on port `9443`. Changing endpoints requires a reviewed configuration change. V1 uses the two URL subscriptions on one TLS connection, with no dynamic subscription, private stream or automatic host fallback.

Combined UTF-8 JSON frames wrap the payload as `{"stream":"<name>","data":{...}}`. Match stream name, event type, symbol and interval. Retain the full original text. Validate documented numeric fields and decimals losslessly. Keep the default timestamp unit of milliseconds.

| Stream | Required payload and sequencing treatment |
|---|---|
| `btcusdt@aggTrade` | Real-time `aggTrade` events carry `E` event time, `T` trade time, `s` symbol, `a` aggregate ID, `f` and `l` trade-ID bounds, `p` price, `q` quantity and `m` maker side. Use symbol and aggregate ID to recognize repeats. Preserve conflicts and unexpected ID transitions as diagnostic evidence. Binance documents aggregation for one taker order, but supplies no contiguous delivery or replay guarantee for this stream. Aggregate or underlying ID skips alone do not prove lost messages. |
| `btcusdt@kline_15m` | UTC `kline` updates carry `E`, `s`, and nested `k` with open `t`, close `T`, interval `i`, final flag `x`, OHLCV and trade bounds/count. The documented update speed is 2 seconds for 15m. Use UTC open time on the 15m grid as candle identity and `x=true` as finality. Detect missing finalized candle keys on that grid. The partial updates and trade-ID bounds do not establish a contiguous message sequence. Kline close time is not a transaction time. |

Binance documents a 24-hour lifetime on `stream.binance.com`, server `ping` every 20 seconds and disconnect if its ping is unanswered for a minute. Reply promptly with a WebSocket pong echoing the exact payload. Unsolicited pongs supply no liveness proof. Observe the server-side ceiling of five client messages per second, counting ping, pong and JSON controls, 1,024 streams per connection and 300 connection attempts per five minutes per IP. V1 uses two streams, sends no application control requests, and reserves pong capacity. Respect an IP-wide budget shared with any other authorized clients.

Log handshakes and closing reasons. Start a planned rotation by 23h55m as a local ceiling, or promptly on a documented `serverShutdown` notice. Close the old session before beginning the next. Treat buffered and in-flight coverage at the boundary as unproven until supported by evidence. A normal WebSocket close handshake, deliberate stop or planned rotation is graceful at the transport level; it does not finalize a segment or establish complete coverage. Unexpected EOF, abnormal close, transport error or 45 seconds without a server ping opens an unresolved gap and stops that session. Use at most three reconnect attempts per incident with 1, 2 and 4 seconds of backoff, a 10-second handshake timeout, and at most 12 connection attempts per rolling five minutes from this collector. Exhausting a budget, or receiving a rate-limit or ban refusal, stops the run. A successful reconnect does not reconstruct missed data.

Recheck the official contract at implementation review and pin the source revision and reviewed settings before operation. Protocol or limit changes require review. [Binance Spot WebSocket Streams](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)

## Holdout boundary

Holdout stays `1795392000000` with its existing meaning. Post-Holdout live captures stay in the separate Live Observation store. They cannot modify historical data, serve as historical PIT proof, or enter the Cycle 3 historical path. Starting live collection grants no forward admission or Holdout access authority.

## Retention and custody

| Layer | Format and custody |
|---|---|
| Raw immutable capture | Zstandard-compressed NDJSON with original WebSocket message text and receipt metadata. Log connect, disconnect and reconnect events. Preserve arrival order and the original messages in finalized segments. |
| Normalized analytical data | Parquet with UTC timestamps and unified versioned columns for normalized events, finalized candles, indicators and regime by window. Bind derived rows to raw identities and the versioned normalization and indicator computation. |

Retain both layers as distinct evidence. Raw capture is never replaced by normalized output. Every file carries a bound manifest with run ID, source identity, symbol and interval, UTC capture start and end, schema version, code digest, file SHA-256, record count, gap count, clock quality and completion status. Pin indicator and regime configuration and bind derived manifests to their raw inputs. Close and verify file bytes before marking a segment complete. On restart, verify the last manifest and append a new segment while preserving prior evidence. Mark any interrupted segment or uncertain interval explicitly.

Every raw segment has independent state `OPEN`, `FINALIZED`, `INTERRUPTED` or `CORRUPTED`. Only successful close, readback of the stored bytes, SHA-256 verification and verification of the decoded message count permit `FINALIZED`. Program exit or transport close alone establishes none of those checks. Preserve an interrupted or corrupted segment and its evidence. A verified segment can belong to a run with an unresolved gap.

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

Synchronize Windows to a trusted time source, measure clock offset and drift, and record measurement evidence and NTP state. Use the following versioned design values. Owner and AUDIT review them before implementation. The collector cannot choose or relax them at runtime.

| Clock control | Proposed bound and action |
|---|---|
| Absolute UTC offset | At most 250 ms including measurement uncertainty |
| Drift | At most 100 ms change in offset per 300 seconds, including uncertainty, measured within one monotonic session |
| Measurement cadence | Trusted Windows/NTP measurement before capture and at least every 300 seconds. Compare UTC and monotonic readings for discontinuities throughout capture |
| Failed measurements | Zero allowed. A failed, stale, untrusted or out-of-bound sample stops the session as INVALID CLOCK |
| NTP unavailable or unsynchronized | Stop before accepting observations, or stop the active run and mark the interval since the last valid measurement unverified |
| Restart or clock session change | Close the prior timing scope, preserve unresolved gaps and start a new clock session with fresh admissible measurements before capture. Never compare monotonic readings across sessions |

A 250 ms offset is under 0.03% of a 900-second candle. Five-minute measurements sample three times per candle, and the drift bound limits movement between samples. These bounds support receipt-time evidence; candle membership and finality still come from the source. Do not infer missing event or transaction times from receipt. Retain late and out-of-order messages with their original arrival metadata and late or out-of-order classification. Any event-time sorting is a derived view. A 15m candle remains incomplete until the source confirms close.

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

Every research run emits an aggregable `research_run_manifest` with a unique run ID, schema version, and UTC start and end. Live capture uses the shared schema with `run_type=LIVE_OBSERVATION`. Mark strategy identity, parameters, opportunity or decision counts, trades and strategy performance as `NOT_APPLICABLE`. Keep observation counts, interval, source and evidence in their applicable fields, and use the run type to keep observation reports separate from strategy-test results. Preserve negative, failed and interrupted results and their available evidence. Never delete a run because its outcome was unfavorable.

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
