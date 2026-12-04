[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ExpectedHead,
    [Parameter(Mandatory)][string]$PythonSha256,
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
$Python = 'E:\ATLAS\Python\python.exe'
. (Join-Path $PSScriptRoot 'atlas-owner-runtime.ps1')
$paths = @($store) + @(@($Trades, $Report, $SnapshotOut) | Where-Object { $_ })
Assert-AtlasRuntime $PSScriptRoot $Python $ExpectedHead $PythonSha256 $paths
$env:TEMP = $store
$env:TMP = $store
$env:TMPDIR = $store
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:BINANCE_LIVE_TEST = '0'
if ($CapturePublicFred) {
    & $Python -I -B (Join-Path $PSScriptRoot 'btc_market_capture.py') --capture-public-fred --store $store --start $Start --end $End
    if ($LASTEXITCODE -ne 0) { throw "BTC public FRED capture failed with exit code $LASTEXITCODE" }
}
if ($Trades) {
    $arguments = @('--store', $store, '--trades', $Trades, '--out', $Report)
    if ($SnapshotOut) { $arguments += @('--snapshot-out', $SnapshotOut) }
    & $Python -I -B (Join-Path $PSScriptRoot 'btc_market_state.py') @arguments
    if ($LASTEXITCODE -ne 0) { throw "BTC market-state report failed with exit code $LASTEXITCODE" }
}
