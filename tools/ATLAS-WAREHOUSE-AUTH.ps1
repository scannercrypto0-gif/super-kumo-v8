[CmdletBinding()]
param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath 'E:\' -PathType Container)) {
    Write-Output 'STOP E_DRIVE_MISSING'
    exit 2
}
try {
    & $Python -B (Join-Path $PSScriptRoot 'warehouse_nine.py') authorize
    exit $LASTEXITCODE
} catch {
    Write-Output 'STOP AUTH_LAUNCH_FAILED'
    exit 2
}
