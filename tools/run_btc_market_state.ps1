[CmdletBinding()]
param(
    [string]$Start,
    [string]$End,
    [string]$Trades,
    [string]$Report,
    [string]$SnapshotOut,
    [switch]$Offline
)
$ErrorActionPreference = 'Stop'
$store = 'E:\ATLAS\MacroStore'
foreach ($path in @($Trades, $Report, $SnapshotOut)) {
    if ($path -and $path -notmatch '^E:\\') {
        throw 'Trade input and report outputs must be absolute paths on E:'
    }
}
if ($PSScriptRoot -notmatch '^E:\\') {
    throw 'Run from the repository on E:'
}
$env:TEMP = $store
$env:TMP = $store
$env:TMPDIR = $store
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:BINANCE_LIVE_TEST = '0'
$arguments = @('--store', $store)
if ($Offline) { $arguments += '--offline' }
if ($Start) { $arguments += @('--start', $Start) }
if ($End) { $arguments += @('--end', $End) }
if ($Trades) { $arguments += @('--trades', $Trades) }
if ($Report) { $arguments += @('--out', $Report) }
if ($SnapshotOut) { $arguments += @('--snapshot-out', $SnapshotOut) }
python -I -B (Join-Path $PSScriptRoot 'btc_market_state.py') @arguments
if ($LASTEXITCODE -ne 0) { throw "BTC market state failed with exit code $LASTEXITCODE" }
