param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ReleaseSha,
    [Parameter(Mandatory = $true)][ValidateSet('2026-11-30','2026-12-01','2026-12-02')][string]$Date,
    [string]$Existing = 'C:\Users\dell\Documents\ATLAS-Launch-f1a0f3fc'
)
$ErrorActionPreference = 'Stop'
$suffix = $Date.Replace('-', '')
if ($Date -eq '2026-11-30') { $suffix += '-1030' }
$root = 'E:\ATLAS\ForwardFirstClose-' + $suffix
$baseline = Join-Path $root 'baseline'
$release = Join-Path $root 'release'
$kernel = Join-Path $root 'kernel'
$remote = 'https://github.com/scannercrypto0-gif/super-kumo-v8.git'
$origin = git -C $Existing remote get-url origin
if ($LASTEXITCODE -ne 0 -or $origin -notin @($remote, $remote.Replace('.git',''))) { throw 'ATLAS_ORIGIN_MISMATCH' }
if (Test-Path -LiteralPath $root) { throw 'FORWARD_ROOT_ALREADY_EXISTS' }
py -3.12 --version
if ($LASTEXITCODE -ne 0) { throw 'PYTHON_312_REQUIRED' }
git -C $Existing fetch --no-tags origin main
if ($LASTEXITCODE -ne 0) { throw 'ATLAS_MAIN_FETCH_FAILED' }
git -C $Existing merge-base --is-ancestor $ReleaseSha FETCH_HEAD
if ($LASTEXITCODE -ne 0) { throw 'ATLAS_RELEASE_NOT_IN_MAIN' }
New-Item -ItemType Directory -Path $root | Out-Null
foreach ($pin in @(
    @{ Path = $release; Sha = $ReleaseSha },
    @{ Path = $baseline; Sha = 'eb49308d61ffdfc24ed5032df2cb541f37c48bfe' },
    @{ Path = (Join-Path $root 'warehouse-code'); Sha = 'ae60b3e367241fec14753ac78e08147603b7af84' }
)) {
    git -C $Existing -c core.autocrlf=false -c core.eol=lf worktree add --detach $pin.Path $pin.Sha
    if ($LASTEXITCODE -ne 0) { throw 'ATLAS_WORKTREE_FAILED' }
    $actual = git -C $pin.Path rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -cne $pin.Sha) { throw 'ATLAS_CHECKOUT_PIN_MISMATCH' }
}
$producer = Get-FileHash -LiteralPath (Join-Path $release 'tools\realtime_market_feed\service.py') -Algorithm SHA256
if ($producer.Hash.ToLowerInvariant() -cne 'ec216c43377d4cef30aaa4f2d53af2a5b0fa31150a932720967a0a1d6dd726c1') { throw 'WS_PRODUCER_BYTES_MISMATCH' }
Push-Location -LiteralPath $baseline
try {
    py -3.12 -B .\tools\first_research_cycle\stage_dependencies.py --output $kernel --fetch
    if ($LASTEXITCODE -ne 0) { throw 'PINNED_DEPENDENCY_STAGE_FAILED' }
} finally {
    Pop-Location
}
py -3.12 -m pip install --user -r (Join-Path $release 'tools\realtime_market_feed\requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'REALTIME_PYTHON_DEPENDENCIES_FAILED' }
Write-Output "FIRST_CLOSE_PREPARED $ReleaseSha $root"
