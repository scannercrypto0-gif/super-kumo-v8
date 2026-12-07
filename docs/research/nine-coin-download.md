# Warehouse gap registry

Owner decision on 2026-12-03 at 21:07 Riyadh, reaffirmed at 21:11,
sets `ETH_DECISION=ACCEPT_AND_DOCUMENT_GAPS`. September 2017 ETH has
420 missing minutes and a malformed close time at native CSV line 8160.
Only the existing exact-byte derivation can correct that field. The ZIP
and publisher checksum are preserved, the derivative carries its own
local checksum and the 420 candles remain missing. A gap does not stop
acquisition. Publisher checksum, schema and conflict errors still stop it.

## Storage and evidence

- The static section catalog lists BTC, top alts, AI, meme, DeFi and
  other, which currently includes oracles. A coin may belong to several sections and has one raw store.
  Section membership is metadata. Only the existing nine-symbol
  acquisition list is enabled. Membership has no market-ranking dependency.
- Before discovery for a coin, its warehouse locks a content-addressed
  catalog contract with the section membership, known publisher incidents,
  Holdout, and warning threshold. Its verified coverage ledger points to
  this contract and to each original archive and checksum by SHA-256.
  The contract seeds the known September 2017 BTC and ETH incidents.
  Existing host data is discovered when acquired or verified by the runner.
  The previously reported BTC count of 35 gaps has no pinned range export
  in this checkout. The live BTC census enumerates the actual pre-Holdout
  ranges from daily shard keys and hashes the eligible shards. It never
  opens later shards or writes the legacy store.
- A published ledger consists of `catalog/<sha256>.gap-registry.json`,
  `receipts/<sha256>.gap-registry.txt`, and one atomically published pointer at
  `catalog/gap-registry.current` for the ledger and its acquisition witness.
  The acquisition witness binds the sealed listing, required keys,
  committed receipts, pending keys and any archive or discovery failure.
  Readers rederive sections, counts, missing ranges and completion from
  those inputs and the native shard census. It carries the coin, section keys,
  stored range and row count, contiguous stored and missing sections,
  and each gap's UTC bounds, missing candle count and source keys.
  Range ends are exclusive. A leading or trailing absence is recorded
  as missing coverage, including a possible pre-inception prefix.
  `repair_status` and `fill_source` are empty. This release adds no
  second source, interpolation, gap repair, or candle-filling job.
- `ACQUIRED_WITH_GAPS` and `ACQUIRED_NO_GAPS` describe exhaustion of
  the eligible publisher listing. `NO_VERIFIED_ROWS` marks a failed acquisition
  with zero committed input. `PARTIAL` covers the sealed listing bounds
  and labels unacquired ranges `ACQUISITION_PENDING`. Only verified missing
  minutes contribute to the gap ratio. `full_history_verified` retains the strict contiguous
  coverage definition. Gaps at or above 1% of the coin's registered
  range or a requested window generate `WARNING_GAP_RATIO`.

## Research

Native queries require verified coverage and refuse registered overlaps. Use
`aql.warehouse.gap_research.research_sections` to read a bounded window as
independent contiguous sections with explicit gaps and a window warning.
`ema_sections` restarts warm-up for every section and discards decisions
whose next fill would leave that section. Consumers should preserve the
section boundaries. The dedicated production research command exposes the
same segmented path. For example, in PowerShell:

```powershell
& 'E:\ATLAS\Python\python.exe' -I -B 'E:\ATLAS\super-kumo-v8\tools\warehouse_gap_research.py' --root E:\ATLAS\DataWarehouse --symbol ETHUSDT --start-ms 1504710000000 --end-ms 1504742400000 --cutoff-ms 1795392000000
```

BTC proof, backtest, frozen comparison and paper replay require the
read-only BTC census and refuse any gap in their fixed strategy windows.
Inspect the real BTC census without writes:

```powershell
& 'E:\ATLAS\Python\python.exe' -I -B 'E:\ATLAS\super-kumo-v8\tools\btc_pipeline_proof.py' --root E:\ATLAS\DataWarehouse --gap-census
```

Legacy native queries that need the original whole-store registry refuse
a mixed pre-/post-Holdout store before opening payloads. The dedicated
BTC readers and census use only eligible shards. The BTC census is
generated from the current shard keys and hashes. It has no independently
pinned persistent ledger. Equality of the scoped inventory fingerprints
covers eligible shard bytes and path metadata. Raw archives and later
shard bytes are outside that comparison. ETH trial and full
acquisition proofs pin their specific ledger, listing and receipt set.
Before fetching ZIPs, discovery writes a separate phase checkpoint that
pins the original listing. Completion must use that pin. The trust
boundary includes the retained discovery checkpoint, source receipts and
publisher checksums. Consistently replacing the ledger, witness and
active pointer does not replace the checkpoint. The check does not
authenticate a store whose trusted anchors have all been replaced.
Later phases independently verify the immutable prior trial from its
original bytes. Standalone ETH correction refuses; use authorized
nine-coin acquisition.

For operators, use the [Saturday runbook](saturday-runbook.md). Pending
commits, undated quarantine ZIPs, and archive or shard ranges crossing
Holdout still stop before payload reads. This applies to direct native
reports and registry snapshots and to the legacy report command. The
writer's existing ingestion and recovery accounting stays separate. Same-host publisher XML support
and owner-device execution are unverified.

### ETHUSDT December 2017 documented Binance publisher anomaly

The sealed catalog identifies
`data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2017-12.zip`
as a Binance publisher-native timestamp defect under
`AQL-BINANCE-NATIVE-ANOMALY-v1`.

- Publisher ZIP SHA-256: `3b6a9be23a2f36d0a2934f9c3b979ada13d0e405f73d69978db637b685389b16`
- CHECKSUM object SHA-256: `56f1b711478524b43e2ed61aa95ecd5157795dd9de3432a9604901d9872dd3b0`
- CSV SHA-256: `609241ea57aa6963f1d8d8b4edba36b07691b5b8971c711cfa160848fdc4f9ec`
- Of 44,564 source rows, 20,403 fail native timestamp validation. There
  are 3 close-time failures and 20,401 off-grid failures, with overlap.
- The coordinator's attested excluded-open inventory contains all
  44,564 opens, from 1512086400000 through 1514764740000.
- The source diagnostics reported the two ranges
  `[[1513591280810,1513592040000],[1513600200000,1513604040000]]`.
  The exclusion applies to the entire month `[1512086400000,1514764800000)`,
  a documented gap of 44,640 minutes. The disposition is `FILE_EXCLUDED`.

Owner decision `AQL-ETH-2017-12-DOCUMENTED-ANOMALY-001`, 2026-12-07.
After native disposition completes, authorized registry synchronization
records `DOCUMENTED_PUBLISHER_ANOMALY` in
`catalog/registry/event-<12-digit-sequence>.json` and binds it to
`catalog/registry/checkpoint-<12-digit-sequence>.json` and the registry
snapshot. The native gap ledger exposes the documented exclusion.

`DATA_NOT_MODIFIED`. `GAPS_NOT_SILENTLY_FILLED`.
`GAP_FILLING_POSTPONED_UNTIL_ACTUAL_OPERATION`. Other unpinned anomalies
remain subject to the existing integrity checks.
