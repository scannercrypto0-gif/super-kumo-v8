[CmdletBinding()]
param(
    [string]$Start,
    [string]$End,
    [string]$Trades,
    [string]$Report,
    [string]$SnapshotOut,
    [switch]$CapturePublicFred
)
$ErrorActionPreference = 'Stop'
$store = 'E:\ATLAS\MacroStore'
if ($PSScriptRoot -notmatch '^E:\\') {
    throw 'Run from the repository on E:'
}
if (!$CapturePublicFred -and ($Start -or $End)) {
    throw 'Dates require explicit -CapturePublicFred authorization.'
}
if (($Trades -and !$Report) -or ($Report -and !$Trades) -or ($SnapshotOut -and !$Report)) {
    throw 'Provide -Trades and -Report together; -SnapshotOut requires both.'
}
if (!$CapturePublicFred -and !$Trades) {
    throw 'Choose -CapturePublicFred or provide -Trades and -Report for an offline report.'
}
$env:TEMP = $store
$env:TMP = $store
$env:TMPDIR = $store
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:BINANCE_LIVE_TEST = '0'
if ($CapturePublicFred) {
    python -I -B (Join-Path $PSScriptRoot 'btc_market_capture.py') --capture-public-fred --store $store --start $Start --end $End
    if ($LASTEXITCODE -ne 0) { throw "BTC public FRED capture failed with exit code $LASTEXITCODE" }
}
if ($Trades) {
    $arguments = @('--store', $store, '--trades', $Trades, '--out', $Report)
    if ($SnapshotOut) { $arguments += @('--snapshot-out', $SnapshotOut) }
    python -I -B (Join-Path $PSScriptRoot 'btc_market_state.py') @arguments
    if ($LASTEXITCODE -ne 0) { throw "BTC market-state report failed with exit code $LASTEXITCODE" }
}
