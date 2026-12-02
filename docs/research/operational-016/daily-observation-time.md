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
or holdout access is part of this evidence. Governance status is recorded in [current state](../../../04_STATE.md). Existing Realtime/History limitations remain separate.
CI and engineering review are not two real Windows MCP cycles or operational
Audit acceptance.

## Exact original History input, without alteration

The independently recorded original terminal is 297,460 bytes and has 34
nonpermitted ranges; its Registry includes 35 internal ranges including the
permitted September gap. Both exceed the legacy per-file/range defaults.
No receipt is shortened, retimestamped or replaced to make it fit.

An explicit monitor config `history_terminal_sha256` pins the staged original
terminal byte SHA. Only this exact matching retrospective, unverified-completeness
continuation schema can use a 512 KiB History input and up to 64 History/Registry
ranges. All other file limits, default 32 ranges, total input bytes/file count,
output quota, refresh CPU/wall limits, seals and freshness rules stay unchanged.
The snapshot exposes this profile in its limits; MCP preserves all up-to-64
ranges rather than applying the legacy 32-range presentation truncation.
Wrong pin/schema, excessive per-file/total input or more than 64 ranges still
fail closed. This is source-report compatibility, never full-history acceptance.

The owner's already-created v2 observation was independently reconciled against
the reviewed helper bytes: Windows CRLF code SHA
`f23129fe7d61d975642a623322f3dff724804e3e7111d56f9803942fbe67ae07`
(LF `5e9ce3683d893b7d1e88cf393eb8379103e1f611b3fd578717d6a20748a039f8`)
and exact input-derived config
`cc8d5ef5a36761d5f29469f7b74f8d255803af8c9d90942e360ada78ad9e53bc`.
Source worker and current live Registry state remain unknown/not attested.

## One approved owner-local handoff

Owner revised sequencing in #205/7240554291: complete scoped isolated execution
and evidence first, independent Audit last. This does not authorize a main merge.
`tools/atlas_operational_016_host.py` is the single foreground handoff, invoked
with an exact reviewed/tested checkout, explicit MCP Python 3.12/3.13 and the
existing owner Realtime Python 3.14.3 environment, plus `--execute-approved`.
It changes no PowerShell execution policy, scheduled task, ACL or old capture.

The handoff takes an OS lock so another controller cannot wait/launch in parallel.
It waits for matching existing feed processes to disappear, without stopping
them. Missing CIM visibility fails closed. Absence establishes non-overlap,
not a successful 24-hour old capture. Once quiescent, it qualifies four fresh
NTP samples using the existing bounded Windows clock formula, verifies runtime,
service/config pins and exact original JSON inputs, reserves input/report space,
and rechecks code/free-space immediately before consuming a durable one-time
source authorization claim. Claim creation is exclusive and never deleted or
reused after failure. Only then can one new isolated BTCUSDT/86,400-second source
session start with the existing native bounded producer exporter. No automatic
source relaunch exists; source retries remain solely the existing feed policy.

The native monitor runs two automatic cycles at >=300-second cadence; the
default metadata revalidation executes before the second. After another 300
seconds and one last metadata readback, a new native monitor process resumes
the same sealed config/output state into foreground-supervised continuous mode.
Exactly three new Daily metadata observations are created, not an indefinitely
growing input history. Source input capacity reserves 290 Realtime reports plus
the three metadata observations. Later expired Daily observations remain stale.
This is not a replacement for an independently observed recurring Daily worker.

Private evidence includes deployment/config hashes, original source references,
clock startup samples and their captured-text digest, actual source PID/run/startup digest, two-cycle receipt,
first successful resumed readback, bounded early events and latest ongoing status.
The native monitor retains its existing eight pairs/8 MB quota. Controller logs
retain at most 256 KiB plus one current-status record; monitor diagnostics retain
at most 64 KiB while still draining stderr. Source console output is not retained:
the native capture DB/events and bounded producer reports remain source evidence.
No raw args or private paths should be copied to public GitHub comments.

The parent remains in the foreground; no reboot persistence/service/task is
installed. Keep its console open. Process groups prevent an ordinary parent
Ctrl-C from being forwarded to the capture. A consumed source claim is never
replayed; if an operator exits, existing monitor config can only be resumed as
a separately verified monitor-only operation. NTP qualification is explicitly
startup-only, not continuous clock certification. Startup and second-cycle
Realtime reports may truthfully be unknown/stale until the event-driven producer
publishes later progress. Two refreshes are not 24-hour acceptance. Every host
status explicitly keeps `operational_accepted=false` for independent final Audit.

Mocks verify waiting, a single source claim/launch, three metadata reads, the
300-second cadence and a new monitor-process resume without importer/source
restart. These are orchestration tests, not Windows/source operational evidence.

The first two native pairs and first resumed pair are frozen before native
retention can remove them. Exact Snapshot/Manifest bytes and all four referenced
producer JSON inputs, original Daily report, source catalog and warehouse import
receipt are preserved with sealed reference indexes. Original noncanonical
History bytes stay unchanged. This archive is bounded to three pairs, 64 files
and 3 MiB; all controller-private evidence together remains bounded to 8 MiB.

After the owned source child exits, a fresh read-only CIM check must establish
quiescence before the existing native observation verifier opens only that new
capture database read-only. The DB/WAL/SHM set is limited to 64 MiB and must stay
unchanged across verification. Exact run, code, config and no-trading bindings
are checked; the native verification time is retained without retiming. One
bounded native proof (8 MiB maximum) and a fixed private evidence ZIP (128 MiB
maximum, no SQLite or active monitor files) are written inside the owned capture.
The monitor continues independently; a blocked verifier is recorded once, never
used to relaunch the source or announce acceptance. Original databases and the
warehouse are not opened by this final source verification. Independent final
Audit must assess coverage, clock and recovery evidence, rather than interpreting
the existence of a ZIP as a successful 24-hour observation.
