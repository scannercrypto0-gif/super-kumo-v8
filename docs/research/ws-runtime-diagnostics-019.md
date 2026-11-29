# 019/B — pinned runtime diagnostics, not an operational restart

This isolated engineering delta starts from legacy PR321 commit
`ae30699c22ee6df982aff48e0ab4cefaf71b887f`. That PR is unmerged and its legacy
supervisor/cycle/continuity tools are not present in main137c778b. It does not
change #340/#343/#344, an installed runtime, the held WS task, or the distinct
already-claimed 016 source session.

## Actual evidence and causality

The latest owner-reported continuity report is HELD at
`LIVE_SERVICE_SEGMENT_FAILED`, with zero verified receipts in its current
activation window. A separate read-only report invocation reproduced
`ModuleNotFoundError: aql.observation`; temporarily adding a verified merged
source tree let that report run. This proves a report invocation/import-path
problem, not the cause of the earlier Nov25 child failure.

The existing supervisor already supplies `cfg.tree/src;cfg.tree` before both
`plan` and `live`. Both production modes unconditionally import the same cycle
module. Normally an identical missing dependency would fail `plan` before
`STARTED`, rather than reach `STARTED` then produce the generic live failure.
The frozen reused base also contains `aql.observation`. Actual installed
module selection/content/environment and the original exception remain
unverified. `ROOT_CAUSE_NOT_PROVEN` therefore remains explicit.

## Narrow changes

1. **Diagnose a generic HOLD without making it resumable.** The existing
   `atlas_ws_resilience_windows.ps1 -Mode Diagnose` now returns its bounded
   sanitized identity and evidence for the generic held case. It reports
   `resume_eligible=false` and a `HOLD_NOT_RESUMABLE` blocker. `authorize` and
   `gate` retain their original strict eligible-HOLD check; no new permit can
   waive the generic reason, expired claim or original evidence bindings.
2. **Read-only deployed import parity.** A standard-library helper uses the
   actual configured interpreter, runtime cwd and production PYTHONPATH. It
   resolves the declared local import closure without executing package
   initializers, verifies origins and file hashes against the installed
   manifest or the exact reused #286/#305 source objects, then invokes only
   `tools.atlas_live_research_cycle --help` in a fresh child. Known lazy
   transport modules and package parents are included. Namespace resolution
   uses inert parent-path stubs only in the resolver; real entrypoint imports
   happen in the separate help child. A mismatched parent initializer is never
   executed during resolution. Missing/external/unpinned source, timeout,
   pipe overflow or incomplete pipe drain blocks readiness.
3. **Bounded future failure evidence before generic HOLD.** The supervisor
   distinguishes PLAN versus LIVE child phase, preserves nonzero native exit
   status and hashes only a bounded normalized merged-stream prefix. It saves
   a create-only, content-addressed `atlas.ws.child-failure.v1` envelope with
   config/cycle pins and an allowlisted exception/module classification.
   It stores no raw market data, private paths, stderr text or credentials.
   PowerShell5's native stderr is captured under a narrowly scoped Continue
   policy, then the prior policy is restored. Failure to write diagnostics
   leaves the original stop classification and fail-closed HOLD path intact.

The child-failure reader verifies small envelopes in the exact current failed
slot, including their filename/body digest and scope. Older supervisors did
not retain this artifact; an absent artifact is `NOT_RETAINED`, never a
reconstructed original exception. Current-runtime pin mismatch remains visible.

## Read/write and source boundaries

Diagnose performs no clock probe, SQLite write, task edit, safety-state change,
network call or source invocation. `-B` and explicit bytecode suppression keep
runtime source files unchanged. Child pipe memory is capped, each helper has a
20-second overall import-check budget plus bounded process cleanup, and an inherited descendant pipe cannot
force synchronous reader closure past its deadline. Readiness PASS means
**the pinned declared/known static local import closure and help entrypoint
passed**, not dynamic completeness, an operating collector, successful
reconnection, full payload custody or 24-hour acceptance.

Only an already-authorized future supervisor execution may write the new
failure envelope. That future write stays under the expected numeric segment
root, rejects reparse paths, flushes durably and verifies readback. Raw stderr
is not represented as a raw-byte digest: the explicit digest scope is the
bounded PowerShell-normalized merged-stream prefix.

## Existing single operator entrypoint

Once this exact engineering candidate is reviewed and present in an isolated
verified checkout, the single read-only interface remains:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<verified-WS-checkout>\tools\atlas_ws_resilience_windows.ps1" -ExpectedCommit "<EXACT_REVIEWED_40_HEX_COMMIT>" -Mode Diagnose
```

Private checkout/root/config/task pins are discovered from the existing unique
task and checked, not invented in this document. No fetch, checkout replacement,
config recopy or key search is part of this command. The task-derived private
paths and source-reference values remain private. Do not use the legacy
continuous `status` mode as a read-only substitute (it updates continuity
state), or `Observe` as a no-write substitute (it writes owner-results).

The old disk-HOLD authorization is consumed/expired and bound to different
HOLD bytes. Neither old permit replay nor replacement of `hold.json` with a
backup is permitted. Any runtime repair/deployment, new eligible recovery
policy, task/schedule change, or fresh/recurring source execution requires its
separate scoped owner authority and reviewed exact pins. This engineering
patch creates no such authority. MCP availability is not an import-parity or
native-recovery prerequisite.

## Focused verification

Generated tests cover diagnostic-only generic HOLD, unchanged Apply refusal,
missing and mismatched package parents, private import failures, exact reused
runtime assembly, known lazy import pinning, timeout/output overflow and a
child with a stdout-inheriting descendant. The existing complete offline WS
harness includes these tests. New PowerShell tests exercise actual Python
stderr/exit capture, allowlisting, fixed envelope size and durable readback on
pwsh and Windows PowerShell5. No owner-host cycle, deployment, source call,
HOLD release, old ticket replay or operational acceptance is asserted.
