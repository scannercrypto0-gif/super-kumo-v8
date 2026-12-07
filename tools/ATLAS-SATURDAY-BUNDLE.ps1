[CmdletBinding()]
param(
    [switch]$NineTrial,
    [switch]$AuthorizeListing,
    [switch]$AttestOwnerListing,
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
    [string]$ExpectedHead,
    [string]$PythonSha256,
    [string]$Python = 'E:\ATLAS\Python\python.exe'
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}

if ($AuthorizeListing -or $AttestOwnerListing) {
    if (-not ($AuthorizeListing -and $AttestOwnerListing) -or
        $NineTrial -or $NineFullEth -or $NineContinue -or $CapturePublicFred) {
        Write-Output 'STOP NINE_LISTING_AUTHORIZATION_STEP_REQUIRED'
        exit 2
    }
    $shell = (Get-Process -Id $PID).Path
    & $shell -NoProfile -NonInteractive -File (Join-Path $PSScriptRoot 'ATLAS-WAREHOUSE-NINE.ps1') `
        -AuthorizeListing -AttestOwnerListing -Python $Python -ExpectedHead $ExpectedHead -PythonSha256 $PythonSha256
    exit $LASTEXITCODE
}

. (Join-Path $PSScriptRoot 'atlas-owner-runtime.ps1')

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
    $nineSteps = @($NineTrial, $NineFullEth, $NineContinue) | Where-Object { $_ }
    if (@($nineSteps).Count -gt 1) { throw 'SELECT_ONE_NINE_COIN_PHASE' }
    if ($SkipBacktest -and -not ($NineTrial -or $NineFullEth -or $NineContinue -or $CapturePublicFred)) {
        throw 'NO_STEPS_SELECTED'
    }
    $root = 'E:\ATLAS\DataWarehouse'
    $reports = Assert-AtlasPath 'E:\ATLAS\reports'
    $scratch = Assert-AtlasPath 'E:\ATLAS\reports\saturday-tmp'
    $research = 'E:\ATLAS\reports\btc_backtest_1'
    $summaryName = 'saturday-summary-' + [Guid]::NewGuid().ToString('N') + '.json'
    $summaryPath = Assert-AtlasPath (Join-Path $reports $summaryName)
    $macro = 'E:\ATLAS\MacroStore'
    $paths = @($reports, $scratch, $summaryPath)
    if ($NineTrial -or $NineFullEth -or $NineContinue -or -not $SkipBacktest) { $paths += $root }
    if ($NineTrial -or $NineFullEth -or $NineContinue) { $paths += 'E:\ATLAS\private' }
    if (-not $SkipBacktest) { $paths += $research }
    if ($CapturePublicFred) { $paths += $macro }
    Assert-AtlasRuntime $tools $Python $ExpectedHead $PythonSha256 $paths

    $env:BINANCE_LIVE_TEST = '0'
    Invoke-Step 'preflight' $false {
        $arguments = @('--expected-head', $ExpectedHead, '--python-sha256', $PythonSha256)
        if ($NineTrial) { $arguments += @('--step', 'trial') }
        if ($NineFullEth) { $arguments += @('--step', 'full-eth') }
        if ($NineContinue) { $arguments += @('--step', 'continue') }
        if ($CapturePublicFred) { $arguments += @('--step', 'fred') }
        if (-not $SkipBacktest) {
            $arguments += @('--step', 'backtest')
            if ($CollectorState) { $arguments += @('--collector-state', $CollectorState) }
            if ($CollectorPolicy) { $arguments += @('--collector-policy', $CollectorPolicy) }
            if ($CollectorPolicyPin) { $arguments += @('--collector-policy-pin', $CollectorPolicyPin) }
            if ($CollectorSourceDayMs) { $arguments += @('--collector-source-day-ms', $CollectorSourceDayMs) }
            if ($CollectorReceiptPin) { $arguments += @('--collector-receipt-pin', $CollectorReceiptPin) }
        }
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
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -TrialOnly -Python $Python -ExpectedHead $ExpectedHead -PythonSha256 $PythonSha256 -ArchiveLimit $ArchiveLimit
    }
    Invoke-Step 'nine-eth-full' (-not $NineFullEth) {
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -Symbols ETHUSDT -Python $Python -ExpectedHead $ExpectedHead -PythonSha256 $PythonSha256
    }
    Invoke-Step 'nine-continue' (-not $NineContinue) {
        & $shell -NoProfile -NonInteractive -File (Join-Path $tools 'ATLAS-WAREHOUSE-NINE.ps1') -Continue -Python $Python -ExpectedHead $ExpectedHead -PythonSha256 $PythonSha256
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
