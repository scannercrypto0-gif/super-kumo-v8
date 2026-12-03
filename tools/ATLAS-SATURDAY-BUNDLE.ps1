[CmdletBinding()]
param(
    [switch]$SkipTopUp,
    [switch]$SkipBacktest,
    [switch]$SkipFred,
    [string]$CollectorEvidence,
    [string]$AuthorizationFile = 'E:\ATLAS\private\btc-warehouse-authority.json',
    [ValidateRange(1,10000)][int]$ArchiveLimit = 12,
    [string]$Python = 'python'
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
        Write-Output "PASS $Name (skipped by owner)"
    } elseif ($script:failed) {
        $results[$Name] = 'NOT_RUN_AFTER_FAILURE'
        Write-Output "FAIL $Name (not run after prior failure)"
    } else {
        try {
            $global:LASTEXITCODE = 0
            & $Command | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "CHILD_EXIT_$LASTEXITCODE" }
            $results[$Name] = 'PASS'
            Write-Output "PASS $Name"
        } catch {
            $results[$Name] = 'FAIL'
            $script:failed = $true
            Write-Output "FAIL $Name"
        }
    }
}

$previous = @{}
foreach ($name in @('TEMP', 'TMP', 'TMPDIR', 'BINANCE_LIVE_TEST', 'PYTHONDONTWRITEBYTECODE')) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    $tools = Assert-AtlasPath $PSScriptRoot
    $root = Assert-AtlasPath 'E:\ATLAS\DataWarehouse'
    $reports = Assert-AtlasPath 'E:\ATLAS\reports'
    $scratch = Assert-AtlasPath 'E:\ATLAS\reports\saturday-tmp'
    $research = Assert-AtlasPath 'E:\ATLAS\reports\btc_backtest_1'
    $summaryPath = Assert-AtlasPath 'E:\ATLAS\reports\saturday-summary.json'
    New-Item -ItemType Directory -Force -Path $reports, $scratch | Out-Null
    $env:TEMP = $scratch
    $env:TMP = $scratch
    $env:TMPDIR = $scratch
    $env:BINANCE_LIVE_TEST = '0'
    $env:PYTHONDONTWRITEBYTECODE = '1'

    Invoke-Step 'preflight' $false {
        $preflightArgs = @()
        if ($CollectorEvidence) {
            $preflightArgs += @('--collector-evidence', (Assert-AtlasPath $CollectorEvidence))
        }
        & $Python -B (Join-Path $tools 'atlas_preflight.py') @preflightArgs
    }
    Invoke-Step 'warehouse-top-up' ([bool]$SkipTopUp) {
        $authority = Assert-AtlasPath $AuthorizationFile
        if ($authority.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'AUTHORIZATION_INSIDE_WAREHOUSE'
        }
        & (Join-Path $tools 'ATLAS-WAREHOUSE-ONE-SHOT.ps1') -Mode Backfill -Root $root `
            -Python $Python -AuthorizationFile $authority -ArchiveLimit $ArchiveLimit
    }
    Invoke-Step 'research-backtest' ([bool]$SkipBacktest) {
        & $Python -B (Join-Path $tools 'btc_research_backtest.py') --root $root --out $research
    }
    Invoke-Step 'fred-capture' ([bool]$SkipFred) {
        & (Join-Path $tools 'run_btc_market_state.ps1') -CapturePublicFred `
            -Start '2023-04-01' -End '2023-10-01'
    }

    $summary = [ordered]@{ status = $(if ($script:failed) { 'FAIL' } else { 'PASS' });
                            orders = 0; trading_authority = 'NONE'; steps = $results }
    $temporary = Join-Path $scratch ([Guid]::NewGuid().ToString('N') + '.json')
    try {
        $summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $temporary -Encoding UTF8
        $summaryPath = Assert-AtlasPath $summaryPath
        if (Test-Path -LiteralPath $summaryPath -PathType Leaf) {
            [IO.File]::Replace($temporary, $summaryPath, $null)
        } else {
            [IO.File]::Move($temporary, $summaryPath)
        }
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
    Write-Output 'PASS summary'
    if ($script:failed) { exit 2 }
} catch {
    Write-Output "STOP $($_.Exception.Message)"
    exit 2
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
