[CmdletBinding()]
param(
    [string[]]$Symbols,
    [switch]$TrialOnly,
    [switch]$Continue,
    [ValidateSet('Backfill','Report')][string]$Mode = 'Backfill',
    [ValidateRange(1,3)][int]$ArchiveLimit = 1,
    [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}
if (($TrialOnly -and $Continue) -or ($Mode -eq 'Report' -and ($TrialOnly -or $Continue))) {
    Write-Output 'STOP NINE_MODE'
    exit 2
}
$operation = if ($TrialOnly) { 'trial' } elseif ($Continue) { 'continue' } else { $Mode.ToLowerInvariant() }
$arguments = @($operation, '--archive-limit', $ArchiveLimit)
if ($Symbols) { $arguments += @('--symbols') + $Symbols }
try {
    & $Python -B (Join-Path $PSScriptRoot 'warehouse_nine.py') @arguments
    exit $LASTEXITCODE
} catch {
    Write-Output 'STOP NINE_LAUNCH_FAILED'
    exit 2
}
