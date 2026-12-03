# Registered BTC Paper replay

Provide an exact, independently verified qualified Paper registration before
running this tool. The runner rechecks the existing signed registration inputs
and checks that the separately pinned registration receipt already exists. A
synthetic-only registration cannot authorize historical warehouse replay.

```powershell
python -B tools\atlas_paper_runner.py --job E:\ATLAS\Paper\runner-job.json --job-sha256 <retained-job-sha256> --dry-run
```

The job is a JSON object with schema `aql.atlas.paper-runner-job.v1` and these fields.

| Field | Value |
|---|---|
| `warehouse_root` | Approved legacy BTC warehouse root, exactly `E:\ATLAS\DataWarehouse` |
| `start_ms`, `end_ms` | UTC millisecond half-open interval aligned to 15 minutes, at most 672 bars |
| `definition` | Exact registered StrategyDefinition receipt with `definition` and `digest` |
| `authorization`, `authorization_sha256` | Qualified registration authorization file on `E:` and its retained SHA-256 |
| `trust_sha256` | Independent retained trust anchor |
| `owner_trust_approval`, `owner_trust_approval_sha256` | Separate owner trust approval file on `E:` and its retained SHA-256 |
| `registration_sha256` | Retained SHA-256 of the existing qualified registration receipt |
| `market_snapshots` | `null`, or an object with `path` on `E:` and `sha256` for a standalone snapshot or list |

Use the same exact command without `--dry-run` to append modeled
`PositionEvent` records to `btc-paper-position-events.jsonl` within the
owner-approved output directory. Use the same job when resuming. Recovery
checks the existing committed journal as a prefix of the recomputed events
and appends missing records to a reserved staging journal. A process crash
before atomic publication leaves the committed journal intact. On restart,
the runner clears only its reserved staging files after acquiring the
OS-released writer lock, then rebuilds the stage. A crash after publication
leaves a completed journal, so rerunning is a no-op. Use this runner alone to
write its named journal. A torn or orphan-locked **committed** journal from
another writer still fails closed under the native integrity contract.
Atomic replacement and native file persistence do not establish a physical
power-loss guarantee on NTFS.

The read-only path uses native 1m warehouse checks and existing 15m projections,
then evaluates the exact strategy AST on closed candles. Entry/exit signals
use simulated next-open fills. Stops or targets reached during a bar are
reported as unobservable rather than credited from OHLCV; unfinished positions
receive no invented exit. Entry context is the latest pinned snapshot
available at the signal close, with explicitly unavailable fields when
evidence is missing. The shared market-state validator rejects unadmitted
sources and snapshots containing fields that were unavailable at their stated
decision time. Holdout requests fail before file reads.

All owner data paths must be native absolute paths on `E:`, without parent
traversal or Windows aliases. The signed journal directory is resolved and
checked for warehouse overlap before writes. Signature verification uses
ephemeral scratch beside the job, outside the warehouse. The report compares BTC-owned
inventory before and after replay and journal publication. The inventory
binds path types and sizes everywhere and file bytes only for canonical daily
SQLite shards ending at or before Holdout. Raw archives, undated files,
sidecars and later shards are metadata-only, so an equal inventory digest
does not attest their bytes. The report names registered taker fees, half
spread and slippage per side as modeled costs.

The model is retrospective, with zero orders, no venue interactions, and
trading authority `NONE`. It supplies no live, PIT, OOS or performance proof.
