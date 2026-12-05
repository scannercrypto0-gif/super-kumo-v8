[CmdletBinding()]
param(
    [string[]]$Symbols,
    [switch]$TrialOnly,
    [switch]$AuthorizeListing,
    [switch]$AttestOwnerListing,
    [switch]$Continue,
    [ValidateSet('Backfill','Report')][string]$Mode = 'Backfill',
    [ValidateRange(1,3)][int]$ArchiveLimit = 1,
    [string]$ExpectedHead,
    [string]$PythonSha256,
    [string]$Python = 'E:\ATLAS\Python\python.exe'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}
if (($AuthorizeListing -and ($TrialOnly -or $Continue -or $Symbols -or $Mode -eq 'Report')) -or
    ($AttestOwnerListing -and -not $AuthorizeListing)) {
    Write-Output 'STOP NINE_MODE'
    exit 2
}
if (($TrialOnly -and $Continue) -or ($Mode -eq 'Report' -and ($TrialOnly -or $Continue))) {
    Write-Output 'STOP NINE_MODE'
    exit 2
}
$operation = if ($TrialOnly) { 'trial' } elseif ($Continue) { 'continue' } else { $Mode.ToLowerInvariant() }
$arguments = @($operation, '--archive-limit', $ArchiveLimit)
if ($AuthorizeListing) {
    $arguments = @('authorize-listing')
    if ($AttestOwnerListing) { $arguments += '--attest-owner-listing' }
}
if ($Symbols) { $arguments += @('--symbols') + $Symbols }
try {
    . (Join-Path $PSScriptRoot 'atlas-owner-runtime.ps1')
    Assert-AtlasRuntime $PSScriptRoot $Python $ExpectedHead $PythonSha256 @(
        'E:\ATLAS\DataWarehouse', 'E:\ATLAS\reports', 'E:\ATLAS\private'
    )
    $env:BINANCE_LIVE_TEST = '0'
    & $Python -I -B (Join-Path $PSScriptRoot 'warehouse_nine.py') @arguments
    exit $LASTEXITCODE
} catch {
    Write-Output "STOP $($_.Exception.Message)"
    exit 2
}
