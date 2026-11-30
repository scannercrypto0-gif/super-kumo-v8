param(
    [Parameter(Mandatory = $true)][string]$Policy,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{64}$')][string]$PolicySha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedCommit
)

$ErrorActionPreference = 'Stop'
$policyPath = (Resolve-Path -LiteralPath $Policy).Path
$repo = Split-Path -Parent $PSScriptRoot
$priorPythonPath = $env:PYTHONPATH
Push-Location -LiteralPath $repo
try {
    $policyHash = (Get-FileHash -LiteralPath $policyPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($policyHash -cne $PolicySha256) { throw 'FORWARD_POLICY_PIN_MISMATCH' }
    $approved = Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json
    if ($approved.schema -cne 'aql.forward.close-pilot-policy.v1' -or
        $null -eq $approved.forward_partition -or $approved.trading_authority -cne 'NONE' -or
        $approved.analysis.symbol -cne 'BTCUSDT' -or $approved.analysis.bar_count -ne 15) {
        throw 'FIRST_CLOSE_FORWARD_POLICY_REQUIRED'
    }
    $closeMs = [long]$approved.analysis.start_ms + 13500000
    if ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge $closeMs) {
        throw 'FIRST_CLOSE_TARGET_ALREADY_CLOSED'
    }
    $summary = & (Join-Path $PSScriptRoot 'RUN-FORWARD-FIRST-CLOSE.ps1') -Policy $policyPath -PolicySha256 $PolicySha256 -ExpectedCommit $ExpectedCommit
    $env:PYTHONPATH = (Join-Path $repo 'src')
    $summary | py -3.12 -B -m tools.realtime_market_feed.first_close_readback $policyPath $PolicySha256
    if ($LASTEXITCODE -ne 0) { throw 'FORWARD_FIRST_CLOSE_READBACK_BLOCKED' }
} finally {
    $env:PYTHONPATH = $priorPythonPath
    Pop-Location
}
