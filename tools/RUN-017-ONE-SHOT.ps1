# AQL-FIRST-INTEGRATED-OPERATION-017: one owner-local action after Work preflight.
# Does not discover drives, read live sources, create approval or modify 016.
[CmdletBinding()]
param([switch]$PreflightOnly)
$ErrorActionPreference = 'Stop'
$required = @(
    'ATLAS017_REGISTRY_SHA256','ATLAS017_CUSTODY_REFERENCE',
    'ATLAS017_RIGHTS_REFERENCE','ATLAS017_ALLOWED_START_MS',
    'ATLAS017_ALLOWED_END_MS','ATLAS017_HOLDOUT_START_MS',
    'ATLAS017_VALID_UNTIL_MS','ATLAS017_OUTPUT_ROOT'
)
$missing = @($required | Where-Object { -not [Environment]::GetEnvironmentVariable($_) })
$export = [Environment]::GetEnvironmentVariable('ATLAS017_DETACHED_EXPORT')
$root = [Environment]::GetEnvironmentVariable('ATLAS017_DETACHED_ROOT')
if ([bool]$export -eq [bool]$root) { $missing += 'ATLAS017_DETACHED_EXPORT xor ATLAS017_DETACHED_ROOT' }
if ($export -and -not [Environment]::GetEnvironmentVariable('ATLAS017_EXPORT_SHA256')) {
    $missing += 'ATLAS017_EXPORT_SHA256'
}
if ($missing.Count -gt 0) {
    throw ('BLOCKED_EXACT_OWNER_SOURCE_INTAKE_MISSING: ' + ($missing -join ', '))
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$previous = $env:PYTHONPATH
try {
    $env:PYTHONPATH = ('src' + [IO.Path]::PathSeparator + '.')
    $python = [Environment]::GetEnvironmentVariable('ATLAS017_PYTHON')
    if ($python) {
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'BLOCKED_EXACT_PINNED_PYTHON_MISSING' }
        $exe = $python
        $prefix = @()
    } else {
        $exe = 'py'
        $prefix = @('-3.12')
    }
    $args = @('-B','-m','tools.atlas_017_owner_one_shot',
        '--registry-sha256', $env:ATLAS017_REGISTRY_SHA256,
        '--custody-reference', $env:ATLAS017_CUSTODY_REFERENCE,
        '--rights-reference', $env:ATLAS017_RIGHTS_REFERENCE,
        '--allowed-start-ms', $env:ATLAS017_ALLOWED_START_MS,
        '--allowed-end-ms', $env:ATLAS017_ALLOWED_END_MS,
        '--holdout-start-ms', $env:ATLAS017_HOLDOUT_START_MS,
        '--valid-until-ms', $env:ATLAS017_VALID_UNTIL_MS,
        '--output', $env:ATLAS017_OUTPUT_ROOT)
    if ($root) { $args += @('--detached-root', $root) }
    else { $args += @('--export', $export, '--export-sha256', $env:ATLAS017_EXPORT_SHA256) }
    if ($PreflightOnly) { $args += '--preflight-only' }
    Push-Location -LiteralPath $repo
    try {
        & $exe @prefix @args
        if ($LASTEXITCODE -ne 0) { throw ("017_RUN_FAILED_EXIT=" + $LASTEXITCODE) }
    } finally { Pop-Location }
} finally {
    $env:PYTHONPATH = $previous
}
