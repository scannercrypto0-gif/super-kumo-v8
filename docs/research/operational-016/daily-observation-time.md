# 016-C — Daily observation time correction

Baseline: merged `fa0d33c7ef900ea9fd62c15202970a497a831b9b`.
Owner authorized isolated correction, Windows/Ubuntu tests and review after
PM #205/7240078933. This change is not merge or host-deployment authority.

## Reproduced defect

The owner imported 1,440 rows for 2026-11-26. The first Daily report was
published 2,656,862 ms after its pre-import observation. The five-minute v1
gate correctly rejected it as stale on first publication. Registry `as_of_ms`
is the last source-event observation, not the time an immutable snapshot was
read or verified. Replacing either timestamp with publication would hide the
actual chronology. A generated native import reproduces the rejection.

## Explicit new evidence, unchanged original receipts

`aql.daily.metadata-observation.v2` wraps the exact canonical original v1
report and pins the exact source catalog, warehouse receipt and sealed Registry
snapshot. Current observation means only that those immutable JSON proofs were
read and cross-validated now. It does not prove the snapshot remains the live
Registry head, revalidate stored bars physically, or establish worker health.

The v1 adapter, old timestamps, five-minute gates, receipts, source validation,
warehouse cap/reserve, and native import default remain unchanged. No replay is
used to obtain freshness. v2 must itself be fresh and have independently supplied
current-producer AND original-producer code/config pins. The original import
tuple, source seal, exact import result, warehouse file SHA, Registry seal,
watermark and unique source match must all bind.

Two evidence kinds exist:

- `IMPORT_COMPLETION`: the explicit new-import entry point uses the existing
  native importer and an optional completion callback. `import_started_ms` is
  the original operation observation; `import_returned_ms` is sampled immediately
  after the native importer returns, not an invented exact internal DB commit
  instant. Their order must precede original report publication, Registry metadata
  readback, current observation and current publication. The new-import path
  rejects an already cataloged source while holding the native writer lock.
- `COMMITTED_EVIDENCE_REVALIDATION`: the default report-only CLI reads the four
  exact pinned JSON inputs. Historical import start/completion fields stay null;
  it never infers missing completion time from file mtime, now or Registry events.
  Source mutation, raw archive access, DB/WAL access and network calls are zero.

The existing import CLI still defaults to v1. Opting into completion status is
explicitly through `tools/atlas_daily_status.py --import-retained`; it is not a
silent scheduler migration. Both successful imports and a postcommit publication
failure leave durable native evidence. Recover a missing report from original
proofs; do not retry admission. The read-only revalidation command requires an
existing canonical original v1 bounded report. If it never existed, this route
blocks rather than fabricating it.

## Existing owner day: report-only handoff after review/deployment authority

Do not run `--import-retained` for the already committed 2026-11-26 source.
The default command requires these explicit arguments (private paths stay local):

| Argument | Required original pin / meaning |
| --- | --- |
| `--original` / `--original-sha256` | Existing bounded Daily v1 report / `26cc88f3021b93cbf6e00ca7b30beab076d84452858e4b54b63cec9fd70c8992` |
| `--catalog` / `--catalog-sha256` | Exact source catalog / `2686d50c7c2b79e1018ae3a23d2720e8960f131c13a2d516f8a8419eac525f44` |
| `--warehouse` / `--warehouse-sha256` | Exact original warehouse receipt / `35a90e373d20be9c14e82fc940fd7b26e02114e9f6df240e4ab550002f014364` |
| `--registry` / `--registry-sha256` | Exact snapshot / internal seal `02116d447e4eb47d85e256f1b24f398f60702c2ca66661b02d37702206a24a40`, not file-byte SHA |
| `--source-code-sha256` | Original owner Windows Daily code `a83a6f780e151dbd93a63b93e19a38be5a82665dfa1a38888add4a8695b04274` |
| `--source-config-sha256` | Original day/ZIP/CHECKSUM config `a52ede38c0378d24e3531dcce5fe7999245895e0581aed22acd3b20d1e2cdfcb` |
| `--output-root` | Existing approved isolated report root, disjoint from every protected root |
| repeated `--protected-root` | Warehouse and all current protected capture/code roots |
| `--sequence` | Explicit unique nonnegative observation sequence below 10^12 |

The old Daily source-code hash independently matches CRLF materialization of
the accepted baseline file; its LF hash is
`a4ef1b09305db376918cd58488524b82aa92fd0357072316891993a856e67cf4`.
Do not normalize source files or change stored evidence to match a pin.

The result returns the new file SHA and producer identity, plus four required
consumer pins: `code_sha256`, `config_sha256`, `source_code_sha256`,
`source_config_sha256`. Establish the current producer code pin independently
from the reviewed deployed file and configuration inputs; do not authorize an
arbitrary report merely by copying self-reported pins.

Configure the existing monitor's private `paths.daily_source` and
`producer_pins.daily`, or its exact `daily-<identity>-` selector. Use a **new sealed
configuration and dedicated monitor output**: v1 source-day sequences exceed
v2 observation sequence bounds. This is not an in-place state migration.
Standalone Early/refresh CLIs with only two Daily pin flags do not provide this
four-pin interface; use the existing monitor's private configuration passthrough.

Revalidation cannot promote Daily to `HEALTHY_PROGRESS`. A separate genuine
worker report must retain its own unknown/stale/failure state. A later metadata
observation is not a later import, updated source price, automatic scheduled
Daily run, or proof of physical Warehouse integrity. v2 expires after five
minutes as well. Repeated execution is not automatically scheduled by this
change; no task or retention of producer inputs is installed or altered.

## Scope and evidence

Only generated sources are used by the regressions, including a 44-minute
simulated import, stale v1 rejection, real sampled completion observation,
read-only old-proof revalidation, chronology/future/pin/chain failures, hardlinks,
bounds, create-only output, no healthy-worker promotion and prevention of replay.
No owner data, active capture, original archive, live DB/WAL, task, trading,
Holdout or G0 is opened. Existing Realtime/History limitations remain separate.
CI and engineering review are not two real Windows MCP cycles or operational
Audit acceptance.
