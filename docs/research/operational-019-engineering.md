# 019 engineering closure: native progress and optional observation

Owner authorization: engineering in isolated branches plus generated tests/CI, received in Work on 29 November 2026 and recorded at #205/7255585651. This does not deploy a candidate, release a HOLD, renew a consumed source claim, launch another session, change scheduling or authorize merge. The frozen existing 016 session remains untouched.

## Changes and acceptance boundaries

* Optional report publication executes outside the native ingestion/acquisition thread, through an allowlisted finite metadata-only child. One in-flight operation, no blocking backlog, bounded payload/output and deadline; uncertain publication degrades the optional lane and is not retried as source work. No active SQLite/WAL is read by this worker. Its report-path checks remain strict. Report failure never rolls back or relabels a native commit.
* Native host ownership/finalization remains independent of optional monitor startup, output, freshness and liveness. Off/degraded monitor states are explicit; absence of three real frozen monitor readbacks is not filled by synthetic evidence. Final native verification still requires owned child exit, fresh process quiescence, exact run/code/config identity and stable source files. Existing single-use claim remains consumed across interruption; there is no automatic source relaunch.
* A closed SQLite database still configured for WAL can create sidecar files even when opened with `mode=ro`. The future native-first finalizer therefore verifies a bounded, hash-bound owned copy of the already quiescent database/sidecars. Original files remain unchanged; no active-source copy/read is permitted. Verification timestamps remain genuine verification times, never backdated availability.
* Historical acquisition can use an externally hashed exact-key plan bound to existing source authority. Admitted partitions and sealed prior unmodified strict rejections are reused instead of reacquired. Explicit publisher checksum recheck can detect a changed source identity; even then the original native validator must pass. Resource bounds and remaining gaps are reported, and an exact subset is never promoted to global full-history proof.

The plan hash is an integrity binding, not a source permission. Existing rights references are opaque decisions; a future execution approval must cover the exact keys/date scope and resource caps. No claim is made that hashing a plan independently proves its legal authorization.
* Daily native admission returns its durable commit and timing before optional observation. Arbitrary synchronous callbacks are removed from the native path. The separate named status projection preserves original source times and truthful UNKNOWN/STALE; optional failures cannot justify reimporting committed sources.

Legacy supervisor runtime diagnostics live in #321, which is separate from merged native source/018 code. Their changes provide read-only diagnosis for an ineligible HOLD and bounded interpreter/module parity/failure evidence. They do not make an ineligible HOLD resumable or prove an earlier failure's cause without its original evidence.

## Verification

Run changed report/controller/Warehouse regressions and affected source integration on the final candidate, including MCP off, stale, malformed, timeout and crash; post-commit exception; single-flight saturation; bounded shutdown and owned-temp cleanup; receipt/replay safety; unchanged rejected source zero reacquisition; changed-source strict validation; resource exhaustion and native authorization/source/Holdout/HOLD negatives. CI records Windows/Ubuntu, Python 3.12/3.13 where supported. Original source/host acceptance is separate from these generated tests.

The accepted #344 native detached engine needs no rewrite. Existing independent engineering Audit for #343/#344 is preserved. Changes-only Audit follows the affected final-tree tests. Operational 016 Audit remains after the actual source's natural completion/private final bundle. No new host activation command is delivered under engineering-only authorization.

## Rollback and release

Do not apply code over the active source/controller. Future deployment must use an independently reviewed exact candidate and a new appropriate scoped host decision. Retain the previously deployed immutable checkout and its claim/evidence. A code rollback uses the prior pinned checkout; never delete or rewind source data, accepted Registry events, native receipts, rejection evidence or consumed authorizations. Any protected merge needs separate owner authorization and fresh required checks/review after the final push; no bypass is permitted.
