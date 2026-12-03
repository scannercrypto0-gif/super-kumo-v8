[CmdletBinding()]
param([switch]$AttestOwnerReferences, [string]$Python = 'python')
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
    & $Python -B (Join-Path $PSScriptRoot 'warehouse_nine.py') authorize --attest-owner-references
    exit $LASTEXITCODE
} catch {
    Write-Output 'STOP AUTH_LAUNCH_FAILED'
    exit 2
}
