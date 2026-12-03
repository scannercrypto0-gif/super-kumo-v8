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
| `warehouse_root` | Legacy BTC warehouse root, for example `E:\ATLAS\DataWarehouse` |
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
checks the existing journal as a prefix of the deterministically recomputed
events and appends only missing events. The native journal refuses torn writes
and stale writer locks, which require operator inspection.

The read-only path uses native 1m warehouse checks and existing 15m projections,
then evaluates the exact strategy AST on closed candles. Entry/exit signals
use simulated next-open fills. Stops or targets reached during a bar are
reported as unobservable rather than credited from OHLCV; unfinished positions
receive no invented exit. Entry context is the latest pinned snapshot
available at the signal close, with explicitly unavailable fields when
evidence is missing. Holdout requests fail before file reads.

The model is retrospective, with zero orders, no venue interactions, and
trading authority `NONE`. It supplies no live, PIT, OOS or performance proof.
