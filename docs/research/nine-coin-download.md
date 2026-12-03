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
  oracles. A coin may belong to several sections and has one raw store.
  Section membership is metadata. Only the existing nine-symbol
  acquisition list is enabled. Membership has no market-ranking dependency.
- Before discovery for a coin, its warehouse locks a content-addressed
  catalog contract with the section membership, known publisher incidents,
  Holdout, and warning threshold. Its verified coverage ledger points to
  this contract and to each original archive and checksum by SHA-256.
  The contract seeds the known September 2017 BTC and ETH incidents.
  Existing host data is discovered when acquired or verified by the runner.
  The previously reported BTC count of 35 gaps has no pinned range export
  in this checkout and is carried as an inventory note.
- A published ledger consists of `catalog/<sha256>.gap-registry.json`,
  `receipts/<sha256>.gap-registry.txt`, and the sealed current pointer at
  `catalog/gap-registry.current`. It carries the coin, section keys,
  stored range and row count, contiguous stored and missing sections,
  and each gap's UTC bounds, missing candle count and source keys.
  Range ends are exclusive. A leading or trailing absence is recorded
  as missing coverage, including a possible pre-inception prefix.
  `repair_status` and `fill_source` are empty. This release adds no
  second source, interpolation, gap repair, or candle-filling job.
- `ACQUIRED_WITH_GAPS` and `ACQUIRED_NO_GAPS` describe exhaustion of
  the eligible publisher listing. `NO_VERIFIED_ROWS` marks a failed acquisition
  with zero committed input. `PARTIAL` covers only committed
  archive bounds. `full_history_verified` retains the strict contiguous
  coverage definition. Gaps at or above 1% of the coin's registered
  range or a requested window generate `WARNING_GAP_RATIO`.

## Research

Native queries of the nine alt stores require a verified current ledger
and refuse registered overlaps. Use
`aql.warehouse.gap_research.research_sections` to read a bounded window as
independent contiguous sections with explicit gaps and a window warning.
`ema_sections` restarts warm-up for every section and discards decisions
whose next fill would leave that section. Consumers should preserve the
section boundaries. The existing BTC proof on its fixed contiguous
window checks the static known-incident registry and retains its strict
completeness check on every native minute. This release does not move
or rewrite the legacy BTC store to catalogue historical ranges.

For operators, use the [Saturday runbook](saturday-runbook.md). Pending
commits, undated quarantine ZIPs, and archive or shard ranges crossing
Holdout still stop before payload reads. Same-host publisher XML support
and owner-device execution are unverified.
