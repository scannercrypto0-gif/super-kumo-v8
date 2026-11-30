param(
    [Parameter(Mandatory = $true)][ValidateSet('Capture','Research')][string]$Mode,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ReleaseSha,
    [Parameter(Mandatory = $true)][ValidateSet('2026-11-30','2026-12-01','2026-12-02')][string]$Date,
    [ValidatePattern('^[a-f0-9]{64}$')][string]$PolicySha256
)
$ErrorActionPreference = 'Stop'
$suffix = $Date.Replace('-', '')
if ($Date -eq '2026-11-30') { $suffix += '-0930' }
$root = 'E:\ATLAS\ForwardFirstClose-' + $suffix
$release = Join-Path $root 'release'
$source = Join-Path $root 'source'
$startTime = 'T00:00:00Z'
if ($Date -eq '2026-11-30') { $startTime = 'T09:30:00Z' }
$start = [DateTimeOffset]::Parse($Date + $startTime)
$target = $start.AddMinutes(225)
$now = [DateTimeOffset]::UtcNow
$head = git -C $release rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $head -cne $ReleaseSha) { throw 'FORWARD_HEAD_PIN_MISMATCH' }
$dirty = git -C $release status --porcelain --untracked-files=no
if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'FORWARD_CHECKOUT_NOT_CLEAN' }
$pin = Get-FileHash -LiteralPath (Join-Path $release 'tools\realtime_market_feed\service.py') -Algorithm SHA256
if ($pin.Hash.ToLowerInvariant() -cne 'ec216c43377d4cef30aaa4f2d53af2a5b0fa31150a932720967a0a1d6dd726c1') { throw 'WS_PRODUCER_BYTES_MISMATCH' }
Push-Location -LiteralPath $release
try {
    if ($Mode -eq 'Capture') {
        if ($now -ge $start) { throw 'FIRST_CLOSE_CAPTURE_START_MISSED' }
        if (Test-Path -LiteralPath $source) { throw 'FORWARD_SOURCE_ROOT_ALREADY_EXISTS' }
        py -3.12 -B -m tools.realtime_market_feed.service --root $source --symbols BTCUSDT --observe-seconds 0 --websocket-only
        if ($LASTEXITCODE -ne 0) { throw 'FORWARD_COLLECTOR_FAILED' }
        return
    }
    if ($now -lt $target.AddMinutes(-14) -or $now -ge $target) { throw 'FIRST_CLOSE_ARMING_WINDOW_INVALID' }
    if (-not $PolicySha256) { throw 'APPROVED_POLICY_SHA256_REQUIRED' }
    & .\tools\RUN-FORWARD-FIRST-CLOSE-VERIFIED.ps1 -Policy (Join-Path $root 'first-close-policy.json') -PolicySha256 $PolicySha256 -ExpectedCommit $ReleaseSha
} finally {
    Pop-Location
}
