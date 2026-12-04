[CmdletBinding()]
param(
    [switch]$AttestOwnerReferences,
    [string]$ExpectedHead,
    [string]$PythonSha256,
    [string]$Python = 'E:\ATLAS\Python\python.exe'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}
if (-not $AttestOwnerReferences) {
    Write-Output 'STOP OWNER_REFERENCE_ATTESTATION_REQUIRED'
    exit 2
}
try {
    . (Join-Path $PSScriptRoot 'atlas-owner-runtime.ps1')
    Assert-AtlasRuntime $PSScriptRoot $Python $ExpectedHead $PythonSha256 @(
        'E:\ATLAS\DataWarehouse', 'E:\ATLAS\reports', 'E:\ATLAS\private'
    )
    $env:BINANCE_LIVE_TEST = '0'
    & $Python -I -B (Join-Path $PSScriptRoot 'warehouse_nine.py') authorize --attest-owner-references
    exit $LASTEXITCODE
} catch {
    Write-Output "STOP $($_.Exception.Message)"
    exit 2
}
