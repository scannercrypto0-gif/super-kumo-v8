[CmdletBinding()]
param(
    [switch]$NineTrial,
    [switch]$NineFullEth,
    [switch]$NineContinue,
    [switch]$SkipBacktest,
    [switch]$CapturePublicFred,
    [ValidateRange(1,3)][int]$ArchiveLimit = 1,
    [string]$CollectorState,
    [string]$CollectorPolicy,
    [string]$CollectorPolicyPin,
    [long]$CollectorSourceDayMs,
    [string]$CollectorReceiptPin,
    [string]$Python = 'E:\ATLAS\venv\Scripts\python.exe'
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}

function Assert-AtlasPath([string]$Value) {
    if ($Value -notmatch '^E:[\\/]ATLAS[\\/]' -or
        $Value.Substring(2).Contains(':') -or
        ($Value -split '[\\/]') -match '^(\.\.|.*[. ]|.*~[0-9]+(\..*)?)$') {
        throw 'ATLAS_E_PATH_REQUIRED'
    }
    $path = [IO.Path]::GetFullPath($Value)
    foreach ($part in @($path) + @(
        for ($parent = [IO.Path]::GetDirectoryName($path); $parent; $parent = [IO.Path]::GetDirectoryName($parent)) {
            $parent
        }
    )) {
        if (Test-Path -LiteralPath $part) {
            if ((Get-Item -LiteralPath $part -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'ATLAS_REPARSE_PATH_DENIED'
            }
        }
    }
    return $path
}

$results = [ordered]@{}
$script:failed = $false
function Invoke-Step([string]$Name, [bool]$Skip, [scriptblock]$Command) {
    if ($Skip) {
        $results[$Name] = 'SKIPPED_BY_OWNER'
        Write-Output "SKIP $Name"
    } elseif ($script:failed) {
        $results[$Name] = 'NOT_RUN_AFTER_FAILURE'
        Write-Output "FAIL $Name (not run after prior failure)"
    } else {
        try {
            $global:LASTEXITCODE = 0
            & $Command
            if ($LASTEXITCODE -ne 0) { throw "CHILD_EXIT_$LASTEXITCODE" }
            $results[$Name] = 'PASS'
            Write-Output "PASS $Name"
        } catch {
            $results[$Name] = 'FAIL'
            $script:failed = $true
            Write-Output "FAIL $Name $($_.Exception.Message)"
        }
    }
}

$previous = @{}
foreach ($name in @('TEMP', 'TMP', 'TMPDIR', 'BINANCE_LIVE_TEST', 'PYTHONDONTWRITEBYTECODE')) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    $shell = (Get-Process -Id $PID).Path
    $tools = Assert-AtlasPath $PSScriptRoot
    if ($SkipBacktest -and -not ($NineTrial -or $NineFullEth -or $NineContinue -or $CapturePublicFred)) {
        throw 'NO_STEPS_SELECTED'
    }
    $Python = Assert-AtlasPath $Python
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'ATLAS_PYTHON_MISSING' }
    $root = Assert-AtlasPath 'E:\ATLAS\DataWarehouse'
    $reports = Assert-AtlasPath 'E:\ATLAS\reports'
    $scratch = Assert-AtlasPath 'E:\ATLAS\reports\saturday-tmp'
    $research = Assert-AtlasPath 'E:\ATLAS\reports\btc_backtest_1'
    $summaryName = 'saturday-summary-' + [Guid]::NewGuid().ToString('N') + '.json'
    $summaryPath = Assert-AtlasPath (Join-Path $reports $summaryName)
    # GetFullPath only normalizes syntax. Resolve paths through the filesystem
    # before writing so volume mappings and detectable short aliases refuse.
    $pathCheck = @'
from pathlib import Path
import sys

paths = [Path(value) for value in sys.argv[1:]]
if paths[0] != Path(sys.executable) or any(
    path.drive.upper() != 'E:' or not path.is_absolute() or path.resolve(strict=False) != path
    for path in paths
):
    print('STOP ATLAS_REAL_PATH_REQUIRED')
    raise SystemExit(2)
'@
    $macro = Assert-AtlasPath 'E:\ATLAS\MacroStore'
    & $Python -I -B -c $pathCheck $Python $tools $root $reports $scratch $research $summaryPath $macro
    if ($LASTEXITCODE -ne 0) { throw 'ATLAS_REAL_PATH_REQUIRED' }

    Invoke-Step 'preflight' $false {
        $arguments = @()
        if ($CollectorState) { $arguments += @('--collector-state', $CollectorState) }
        if ($CollectorPolicy) { $arguments += @('--collector-policy', $CollectorPolicy) }
        if ($CollectorPolicyPin) { $arguments += @('--collector-policy-pin', $CollectorPolicyPin) }
        if ($CollectorSourceDayMs) { $arguments += @('--collector-source-day-ms', $CollectorSourceDayMs) }
        if ($CollectorReceiptPin) { $arguments += @('--collector-receipt-pin', $CollectorReceiptPin) }
        & $Python -I -B (Join-Path $tools 'atlas_preflight.py') @arguments
    }
    if ($script:failed) { throw 'PREFLIGHT_BASE_REQUIREMENTS' }

    New-Item -ItemType Directory -Force -Path $reports, $scratch | Out-Null
    $env:TEMP = $scratch
    $env:TMP = $scratch
    $env:TMPDIR = $scratch
    $env:BINANCE_LIVE_TEST = '0'
    $env:PYTHONDONTWRITEBYTECODE = '1'

    Invoke-Step 'nine-eth-trial' (-not $NineTrial) {
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -TrialOnly -Python $Python -ArchiveLimit $ArchiveLimit
    }
    Invoke-Step 'nine-eth-full' (-not $NineFullEth) {
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -Symbols ETHUSDT -Python $Python
    }
    Invoke-Step 'nine-continue' (-not $NineContinue) {
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -Continue -Python $Python
    }
    Invoke-Step 'research-backtest' ([bool]$SkipBacktest) {
        & $Python -I -B (Join-Path $tools 'btc_research_backtest.py') --root $root --out $research
    }
    Invoke-Step 'fred-capture' (-not $CapturePublicFred) {
        & $Python -I -B (Join-Path $tools 'btc_market_capture.py') --capture-public-fred `
            --store $macro --start '2023-04-01' --end '2023-10-01'
    }

    $summary = [ordered]@{ status = $(if ($script:failed) { 'FAIL' } else { 'PASS' });
                            orders = 0; trading_authority = 'NONE'; steps = $results }
    $temporary = Join-Path $scratch ([Guid]::NewGuid().ToString('N') + '.json')
    try {
        $summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $temporary -Encoding UTF8
        $summaryPath = Assert-AtlasPath $summaryPath
        [IO.File]::Move($temporary, $summaryPath)
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
    Write-Output "PASS summary $summaryPath"
    if ($script:failed) { exit 2 }
} catch {
    Write-Output "STOP $($_.Exception.Message)"
    exit 2
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
