# Offline alt EMA research

Use the pinned checkout and Python on E:. Select ETHUSDT first, then any
other acquired symbol from the nine-coin scope. For example, this command
requests an exclusive UTC window and uses the supplied observation cutoff.

```powershell
$ErrorActionPreference = 'Stop'
$tools = 'E:\ATLAS\super-kumo-v8\tools'
$python = 'E:\ATLAS\Python\python.exe'
. (Join-Path $tools 'atlas-owner-runtime.ps1')
Assert-AtlasRuntime $tools $python $env:ATLAS_SATURDAY_HEAD $env:ATLAS_SATURDAY_PYTHON_SHA256 @('E:\ATLAS\DataWarehouse', 'E:\ATLAS\reports\eth-ema-research.json')
& $python -I -B 'E:\ATLAS\super-kumo-v8\tools\alt_research_backtest.py' --root E:\ATLAS\DataWarehouse --out E:\ATLAS\reports\eth-ema-research.json --symbol ETHUSDT --start-ms 1504710000000 --end-ms 1504742400000 --cutoff-ms 1795392000000 --allow-gaps
```

Use a verified acquisition ledger and a window of up to seven days.
The default rejects verified missing ranges and acquisition-pending
overlaps. Explicit `--allow-gaps` includes the ranges in the report and
simulates each contiguous section with independent capital and EMA
warm-up. Thin sections remain labelled `INSUFFICIENT_WARMUP`. An open
position is marked at that section's last close. Its state is discarded
before the next section. There is no combined equity result.

The report is deterministic and immutable. Use another E: report filename
for changed inputs. This is retrospective research with placeholder costs,
zero orders and no trading authority. The command does not authorize Paper
replay or make publisher requests.
