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
$pins = $null; if ($env:ATLAS_SATURDAY_HEAD -cnotmatch '\A[0-9a-f]{40}\z' -or $env:ATLAS_SATURDAY_PYTHON_SHA256 -notmatch '\A[0-9a-f]{64}\z') { throw 'STOP ATLAS_RUNTIME_PINS_REQUIRED' }; $pins = @{ ExpectedHead = $env:ATLAS_SATURDAY_HEAD; PythonSha256 = $env:ATLAS_SATURDAY_PYTHON_SHA256 }; 'PASS pins loaded'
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

Run each selected row as a separate command. A failed prerequisite stops
dependent rows. For every bundle row, require exit code zero, the named
`PASS <step>` marker, and `status: PASS` in the JSON at the printed summary
path. `PASS summary` means the file was written and may appear before exit
code 2 when a child step failed. Treat any `FAIL <step>`, `STOP`, or nonzero
exit as failure. The three nine-coin phases and FRED capture require
explicit network opt-in. Do not retry an integrity STOP or bypass it with
a legacy launcher.

| Step | PowerShell command | PASS condition | STOP and resume |
| --- | --- | --- | --- |
| Authorize the ETH trial before Saturday | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-AUTH.ps1' @pins -AttestOwnerReferences` | `PASS authority` after you have checked the three exact references in `tools/warehouse_nine.py` against your own records. This creates `E:\ATLAS\private\warehouse-gap-authority.json` under the new scope. | STOP on missing attestation, pin mismatch or conflicting immutable record. Correct the prerequisite and rerun; preserve any conflicting record. |
| Attest the separate public listing permission | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -AuthorizeListing -AttestOwnerListing` | `PASS listing authority`, after you verify the December 5 owner reference. Creates `E:\ATLAS\private\warehouse-listing-authority.json` with no network call. | STOP on missing attestation, pin mismatch or conflicting immutable record. |
| Bound the public ETH trial | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -NineTrial -ArchiveLimit 1` | `PASS nine-eth-trial` and a successful bundle result. The authority, lock, free space and retained archive census are checked before publisher discovery. | On a transport-only failure without a pending commit, repeat the identical command. On missing publisher XML, Holdout, quarantine or pending commit, retain the evidence and stop. |
| Acquire full ETH | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -NineFullEth` | `PASS nine-eth-full` and a successful bundle result; the eligible listing is exhausted and the sealed ETH ledger records any gaps. | STOP on missing trial evidence, pending commit, incomplete acquisition or integrity error. On transport-only interruption without a pending commit, rerun this same command. |
| Inspect ETH offline | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1' @pins -Mode Report -Symbols ETHUSDT` | `PASS nine report`; the output describes recorded coverage and does not approve continuation. | STOP on ineligible archives/shards or a pending commit. Preserve the store. Run again only after a separately verified recovery. |
| Acquire the remaining eight | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -NineContinue` | `PASS nine-continue` and a successful bundle result; each coin has its own verified ledger. The prerequisite is an accepted full ETH acquisition with its current verified ledger. | STOP on stale ETH evidence, incomplete acquisition or integrity error. On transport-only interruption without a pending commit, rerun this same command. |
| Run BTC research offline | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -CollectorState $env:ATLAS_COLLECTOR_STATE -CollectorPolicy $env:ATLAS_COLLECTOR_POLICY -CollectorPolicyPin $env:ATLAS_COLLECTOR_POLICY_PIN -CollectorSourceDayMs $env:ATLAS_COLLECTOR_SOURCE_DAY_MS -CollectorReceiptPin $env:ATLAS_COLLECTOR_RECEIPT_PIN` | `PASS research-backtest` and a successful bundle result. | STOP on missing or invalid verified collector evidence, missing BTC coverage, changed inventory, or pending publication. Preserve the warehouse; after correcting the prerequisite, repeat the same command. |
| Build BTC market-state snapshots and regime report | `& 'E:\ATLAS\super-kumo-v8\tools\run_btc_market_state.ps1' @pins -CapturePublicFred -Start 2023-04-01 -End 2023-10-01 -Trades E:\ATLAS\reports\btc_backtest_1\btc-research-backtest.json -Report E:\ATLAS\reports\btc_market_state.json -SnapshotOut E:\ATLAS\reports\btc_market_snapshots.json` | PASS when the launcher exits zero and publishes both JSON outputs from the completed BTC backtest. UNKNOWN states may occur when no capture was available at a trade's decision time. | STOP on a missing or invalid backtest report, unsafe path, failed capture validation, or failed report publication. Rerun the same command after resolving the error. A report-only rerun omits the capture switch and both dates. |
| Capture public FRED observations | `& 'E:\ATLAS\super-kumo-v8\tools\ATLAS-SATURDAY-BUNDLE.ps1' @pins -SkipBacktest -CapturePublicFred` | `PASS fred-capture` and a successful bundle result. MacroStore may start absent or empty. | On transport interruption, repeat the same command to reuse verified chunks. STOP on a checksum or path failure and retain the evidence. |

The market-state launcher verifies the approved checkout and pinned Python.
The combined row explicitly authorizes keyless FRED capture. For an offline
report-only rerun, retain the pins and report arguments and omit
`-CapturePublicFred`, `-Start` and `-End`. Capturing today does not make observations available
for past trade decisions. See [BTC market-state research](btc-market-state.md).

## Coverage warnings

The owner decision accepts documented missing candles. September 2017 ETH
keeps its 420-minute gap and logs the pinned close-time anomaly. A
`WARNING_GAP_RATIO` marks a gap rate of at least 1% and is compatible with
an acquisition PASS. A gap-free research window is a separate check.
Use the [warehouse gap registry](nine-coin-download.md) for artifact paths
and mandatory research reads. No repair or second-source fill runs in
this session.

## Offline census and acquired-alt research

After the checkout and interpreter checks above, the owner can inspect the
BTC pre-Holdout gap census before the BTC backtest.

```powershell
$ErrorActionPreference = 'Stop'
$tools = 'E:\ATLAS\super-kumo-v8\tools'
$python = 'E:\ATLAS\Python\python.exe'
. (Join-Path $tools 'atlas-owner-runtime.ps1')
Assert-AtlasRuntime $tools $python $env:ATLAS_SATURDAY_HEAD $env:ATLAS_SATURDAY_PYTHON_SHA256 @('E:\ATLAS\DataWarehouse')
& $python -I -B 'E:\ATLAS\super-kumo-v8\tools\btc_pipeline_proof.py' --root E:\ATLAS\DataWarehouse --gap-census
```

PASS means exit zero and a JSON coverage census. It is generated from the
admitted shards. STOP on cutoff, inventory or warehouse integrity errors.
Preserve the evidence and rerun after the underlying prerequisite is resolved.

After ETH acquisition and its offline Report step pass, follow the command
in [offline alt EMA research](alt-ema-research.md). PASS means exit zero
with an immutable JSON report SHA. With explicit gap reporting, check the
gap ranges and insufficient-warmup sections. STOP on unverified coverage,
cutoff or immutable output conflict. Resolve the prerequisite and retry
with the same window, or select a new output name for changed inputs.

## Remaining owner inputs

Provide the audited release and trusted Python pins, E: capacity, verified
archive authority and exact collector evidence. FRED and archive capture
require their explicit opt-ins. Live Paper activation is outside this
session checklist. It requires a separately admitted release, a genuinely
qualified and signed exact strategy registration and owner trust, approved
live feed and clock scope, and verified entry-to-exit readback.
