[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-fA-F0-9]{40}$')]
    [string]$MergedSha,
    [string]$SourceRepo = (Split-Path -Parent $PSScriptRoot),
    [string]$WarehouseRoot = 'E:\ATLAS\DataWarehouse',
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$sourcePath = (Resolve-Path -LiteralPath $SourceRepo).ProviderPath
$warehousePath = (Resolve-Path -LiteralPath $WarehouseRoot).ProviderPath
$tempRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).ProviderPath
foreach ($path in @($sourcePath, $warehousePath, $tempRoot)) {
    if ($path.StartsWith('\\')) { throw 'Use local paths for the offline proof.' }
}
foreach ($protected in @($sourcePath, $warehousePath)) {
    $prefix = $protected.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if ($tempRoot.Equals($protected, [StringComparison]::OrdinalIgnoreCase) -or
        $tempRoot.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The temporary workspace must be outside the source repository and warehouse.'
    }
}
$scratch = Join-Path $tempRoot ('atlas-btc-proof-' + [Guid]::NewGuid().ToString('N'))

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command exited with $LASTEXITCODE" }
}

$removed = @(Get-ChildItem Env: | Where-Object Name -like 'AQL_*')
$restore = @{}
foreach ($name in @('BINANCE_LIVE_TEST', 'GIT_ALLOW_PROTOCOL', 'GIT_NO_LAZY_FETCH', 'PYTHONPATH', 'PYTHONHOME')) {
    $restore[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
New-Item -ItemType Directory -Path $scratch | Out-Null
try {
    foreach ($entry in $removed) { [Environment]::SetEnvironmentVariable($entry.Name, $null, 'Process') }
    [Environment]::SetEnvironmentVariable('PYTHONPATH', $null, 'Process')
    [Environment]::SetEnvironmentVariable('PYTHONHOME', $null, 'Process')
    $env:BINANCE_LIVE_TEST = '0'
    $env:GIT_ALLOW_PROTOCOL = 'file'
    $env:GIT_NO_LAZY_FETCH = '1'
    $names = ($removed | ForEach-Object { $_.Name }) -join ', '
    Write-Host "AQL_* removed ($($removed.Count)): $names"
    Write-Host 'BINANCE_LIVE_TEST=0; local clone; no dependency downloads'

    $clone = Join-Path $scratch 'checkout'
    $venv = Join-Path $scratch 'venv'
    $hooks = Join-Path $scratch 'no-hooks'
    New-Item -ItemType Directory -Path $hooks | Out-Null
    Invoke-Checked git @('-c', "core.hooksPath=$hooks", 'clone', '--no-local', '--no-checkout',
                         '--no-recurse-submodules', '--', $sourcePath, $clone)
    Invoke-Checked git @('-C', $clone, '-c', "core.hooksPath=$hooks",
                         'checkout', '--detach', $MergedSha)
    $actual = Invoke-Checked git @('-C', $clone, 'rev-parse', 'HEAD')
    if ($actual -ne $MergedSha) { throw 'Merged SHA mismatch.' }
    Write-Host "Commit $actual; temporary workspace $scratch"

    Invoke-Checked $Python @('-B', '-m', 'venv', '--without-pip', $venv)
    $runner = Join-Path $venv 'Scripts\python.exe'
    $script = Join-Path $clone 'tools\btc_pipeline_proof.py'
    Invoke-Checked $runner @('-B', $script, '--root', $warehousePath)
}
finally {
    foreach ($entry in $removed) {
        [Environment]::SetEnvironmentVariable($entry.Name, $entry.Value, 'Process')
    }
    foreach ($name in $restore.Keys) {
        [Environment]::SetEnvironmentVariable($name, $restore[$name], 'Process')
    }
    Remove-Item -LiteralPath $scratch -Recurse -Force
}
