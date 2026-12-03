# Saturday owner runbook

Use the approved integrated checkout at `E:\ATLAS\super-kumo-v8` and the
standalone Python installation at `E:\ATLAS\Python\python.exe`. Before
Saturday, obtain the full approved release commit and the SHA-256 of that
trusted Python installation from your release and installation records. Set
`ATLAS_SATURDAY_HEAD` and `ATLAS_SATURDAY_PYTHON_SHA256` in the owner shell
from those records. Do not generate the expected values from the files
being checked. Keep the checkout clean, including ignored files, and keep
evidence and all outputs outside it. The launchers check the actual
interpreter, repository path, checkout commit and cleanliness.

Use the following setup command once in PowerShell. PASS means it prints
`PASS pins loaded`. STOP means the release or installation pin is missing
or malformed. Set both trusted values and rerun setup.

```powershell
if ($env:ATLAS_SATURDAY_HEAD -cnotmatch '^[0-9a-f]{40}$' -or $env:ATLAS_SATURDAY_PYTHON_SHA256 -notmatch '^[0-9a-f]{64}$') { throw 'STOP ATLAS_RUNTIME_PINS_REQUIRED' }; $pins = @{ ExpectedHead = $env:ATLAS_SATURDAY_HEAD; PythonSha256 = $env:ATLAS_SATURDAY_PYTHON_SHA256 }; 'PASS pins loaded'
```

For the BTC row only, take the collector state directory, policy path,
policy SHA-256, source day in UTC milliseconds and successful receipt
SHA-256 from the existing collector evidence. Before Saturday, set
`ATLAS_COLLECTOR_STATE`, `ATLAS_COLLECTOR_POLICY`,
`ATLAS_COLLECTOR_POLICY_PIN`, `ATLAS_COLLECTOR_SOURCE_DAY_MS` and
`ATLAS_COLLECTOR_RECEIPT_PIN` from those records. Use the actual E:/ATLAS
paths outside the warehouse and checkout. The offline preflight verifies
the policy, claim and receipt. Missing collector evidence stops only the
BTC row. ETH trial and FRED can run before there are any macro observations.

Run each selected row as a separate command. A failure stops that row.
Only the ETH trial and FRED capture opt in to network access. Do not retry
an integrity STOP or bypass it with a legacy launcher.

| Step | PowerShell command | PASS condition | STOP and resume |
| --- | --- | --- | --- |
| Authorize the ETH trial before Saturday | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-AUTH.ps1' @pins -AttestOwnerReferences` | `PASS authority` after you have checked the three exact references in `tools/warehouse_nine.py` against your own records. | STOP on missing attestation, pin mismatch or conflicting immutable record. Correct the prerequisite and rerun; preserve any conflicting record. |
| Bound the public ETH trial | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -NineTrial -ArchiveLimit 1` | `PASS nine-eth-trial` and a PASS summary. The authority, lock, free space and retained archive census are checked before publisher discovery. | On a transport-only failure without a pending commit, repeat the identical command. On missing publisher XML, gap, Holdout, quarantine or pending commit, retain the evidence and stop. |
| Inspect the ETH trial offline | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1' @pins -Mode Report -Symbols ETHUSDT` | `PASS nine report`; the output describes recorded coverage and does not approve continuation. | STOP on ineligible archives/shards or a pending commit. Preserve the store. Run again only after a separately verified recovery. |
| Run BTC research offline | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -CollectorState $env:ATLAS_COLLECTOR_STATE -CollectorPolicy $env:ATLAS_COLLECTOR_POLICY -CollectorPolicyPin $env:ATLAS_COLLECTOR_POLICY_PIN -CollectorSourceDayMs $env:ATLAS_COLLECTOR_SOURCE_DAY_MS -CollectorReceiptPin $env:ATLAS_COLLECTOR_RECEIPT_PIN` | `PASS research-backtest` and a PASS summary. | STOP on missing or invalid verified collector evidence, missing BTC coverage, changed inventory, or pending publication. Preserve the warehouse; after correcting the prerequisite, repeat the same command. |
| Capture public FRED observations | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -CapturePublicFred` | `PASS fred-capture` and a PASS summary. MacroStore may start absent or empty. | On transport interruption, repeat the same command to reuse verified chunks. STOP on a checksum or path failure and retain the evidence. |

## Full ETH and the remaining eight

Leave both steps out of Saturday. September 2017 ETH has a publisher
close-time anomaly and a 420-minute gap. ETH_DECISION is PENDING. Selecting
`-NineFullEth`, `-NineContinue`, or standalone full backfill returns
`STOP ETH_FULL_HISTORY_BLOCKED_2017_09_GAP` before acquisition. There is no
Saturday resume command for these steps. A trial PASS does not alter this
decision. A separately reviewed release with an accepted gap-free source
is required before rescheduling.
