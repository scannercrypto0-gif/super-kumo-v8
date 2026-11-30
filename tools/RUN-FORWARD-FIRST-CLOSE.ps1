param(
    [Parameter(Mandatory = $true)][string]$Policy,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{64}$')][string]$PolicySha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedCommit,
    [switch]$Continuous,
    [string]$OwnerGrant,
    [ValidatePattern('^[a-f0-9]{64}$')][string]$OwnerGrantSha256,
    [string]$PreviousGrant,
    [ValidatePattern('^[a-f0-9]{64}$')][string]$PreviousGrantSha256
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$policyPath = (Resolve-Path -LiteralPath $Policy).Path
Push-Location -LiteralPath $repo
try {
    $head = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $head -cne $ExpectedCommit) { throw 'FORWARD_HEAD_PIN_MISMATCH' }
    $dirty = git status --porcelain --untracked-files=no
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'FORWARD_CHECKOUT_NOT_CLEAN' }
    if ((Get-FileHash -LiteralPath $policyPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $PolicySha256) {
        throw 'FORWARD_POLICY_PIN_MISMATCH'
    }
    if ($Continuous) {
        if (-not $OwnerGrant -or -not $OwnerGrantSha256) { throw 'FORWARD_CONTINUOUS_OWNER_GRANT_REQUIRED' }
        if ([bool]$PreviousGrant -ne [bool]$PreviousGrantSha256) { throw 'FORWARD_PREVIOUS_GRANT_PAIR_REQUIRED' }
        $grantPath = (Resolve-Path -LiteralPath $OwnerGrant).Path
        $arguments = @('-3.12', '-B', '-m', 'tools.realtime_market_feed.close_pilot',
            $policyPath, $PolicySha256, '--continuous', '--owner-grant', $grantPath, $OwnerGrantSha256)
        if ($PreviousGrant) {
            $priorGrantPath = (Resolve-Path -LiteralPath $PreviousGrant).Path
            $arguments += @('--previous-grant', $priorGrantPath, $PreviousGrantSha256)
        }
        & py @arguments
        if ($LASTEXITCODE -ne 0) { throw 'FORWARD_CONTINUOUS_BLOCKED' }
        return
    }
    $policyDoc = Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json
    $closeMs = [long]$policyDoc.analysis.start_ms + [long]$policyDoc.analysis.bar_count * 900000
    $attemptAt = $closeMs + 25000
    $remaining = $attemptAt - [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    if ($remaining -gt 900000) { throw 'FORWARD_FIRST_CLOSE_NOT_WITHIN_NEXT_TICK' }
    while ($remaining -gt 0) {
        Start-Sleep -Milliseconds ([int][Math]::Min(2000, $remaining))
        $remaining = $attemptAt - [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    }
    py -3.12 -B -m tools.realtime_market_feed.close_pilot $policyPath $PolicySha256 --fixed-close
    if ($LASTEXITCODE -ne 0) { throw 'FORWARD_PILOT_BLOCKED' }
} finally {
    Pop-Location
}
