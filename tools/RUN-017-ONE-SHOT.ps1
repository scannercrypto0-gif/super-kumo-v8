# AQL-FIRST-INTEGRATED-OPERATION-017: one owner-local action after Work preflight.
# Does not discover drives, read live sources, create approval or modify 016.
[CmdletBinding()]
param([switch]$PreflightOnly, [string]$IntakeFile, [string]$IntakeSha256,
      [string]$ExpectedCommit)
$ErrorActionPreference = 'Stop'
$required = @(
    'ATLAS017_REGISTRY_SHA256','ATLAS017_CUSTODY_REFERENCE',
    'ATLAS017_RIGHTS_REFERENCE','ATLAS017_ALLOWED_START_MS',
    'ATLAS017_ALLOWED_END_MS','ATLAS017_HOLDOUT_START_MS',
    'ATLAS017_VALID_UNTIL_MS','ATLAS017_OUTPUT_ROOT'
)
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$optional = @('ATLAS017_DETACHED_EXPORT','ATLAS017_EXPORT_SHA256','ATLAS017_DETACHED_ROOT','ATLAS017_PYTHON')
$saved = @{}
try {
    if ($IntakeFile) {
        if ($IntakeSha256 -cnotmatch '^[a-f0-9]{64}$' -or $ExpectedCommit -cnotmatch '^[a-f0-9]{40}$') {
            throw '017_PINNED_INTAKE_AND_RUNNER_REQUIRED'
        }
        $head = & git -C $repo rev-parse HEAD
        if ($LASTEXITCODE -ne 0 -or $head -cne $ExpectedCommit) { throw '017_RUNNER_HEAD_MISMATCH' }
        & git -C $repo diff --quiet HEAD --
        if ($LASTEXITCODE -ne 0) { throw '017_RUNNER_TRACKED_FILES_MODIFIED' }
        $file = Get-Item -Force -LiteralPath $IntakeFile
        if ($file.PSIsContainer -or $file.Length -gt 16384 -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '017_INTAKE_FILE_SCOPE'
        }
        $stream = [IO.File]::OpenRead($file.FullName)
        try {
            if ($stream.Length -le 0 -or $stream.Length -gt 16384) { throw '017_INTAKE_FILE_SCOPE' }
            $bytes = New-Object byte[] ([int]$stream.Length)
            $offset = 0
            while ($offset -lt $bytes.Length) {
                $count = $stream.Read($bytes, $offset, $bytes.Length - $offset)
                if ($count -le 0) { throw '017_INTAKE_READ_INCOMPLETE' }
                $offset += $count
            }
            if ($stream.ReadByte() -ne -1) { throw '017_INTAKE_READ_DRIFT' }
        } finally { $stream.Dispose() }
        $hasher = [Security.Cryptography.SHA256]::Create()
        try { $sha = [BitConverter]::ToString($hasher.ComputeHash($bytes)).Replace('-','').ToLowerInvariant() }
        finally { $hasher.Dispose() }
        if ($sha -cne $IntakeSha256) { throw '017_INTAKE_PIN_MISMATCH' }
        $doc = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -ErrorAction Stop
        if ($doc.schema -cne 'aql.017.private-owner-intake.v1' -or -not $doc.environment) {
            throw '017_INTAKE_SCHEMA'
        }
        foreach ($prop in $doc.environment.PSObject.Properties) {
            if ($prop.Name -cnotin ($required + $optional) -or $prop.Value -isnot [string]) {
                throw '017_INTAKE_FIELD'
            }
        }
        foreach ($key in ($required + $optional)) {
            $saved[$key] = [Environment]::GetEnvironmentVariable($key)
            $property = $doc.environment.PSObject.Properties[$key]
            $replacement = if ($property) { $property.Value } else { $null }
            [Environment]::SetEnvironmentVariable($key, $replacement)
        }
    }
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
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
}
