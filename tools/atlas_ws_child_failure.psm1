# Diagnostic helpers for explicitly supplied child processes and evidence paths.
function Invoke-CapturedCycle([string]$Python,[string[]]$Arguments) {
    $start=[Diagnostics.ProcessStartInfo]::new()
    $start.FileName=$Python
    # ProcessStartInfo.Arguments is the common PS5/PS7 API. Quote according to
    # the native argv rules, including trailing backslashes and literal quotes.
    $encoded=foreach($argument in $Arguments){
        '"'+(($argument -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1')+'"'
    }
    $start.Arguments=$encoded -join ' '
    $start.WorkingDirectory=(Get-Location).ProviderPath
    $start.UseShellExecute=$false
    $start.RedirectStandardOutput=$true
    $start.RedirectStandardError=$true
    $start.StandardOutputEncoding=[Text.Encoding]::UTF8
    $start.StandardErrorEncoding=[Text.Encoding]::UTF8
    $start.EnvironmentVariables['PYTHONIOENCODING']='utf-8'
    $process=[Diagnostics.Process]::Start($start)
    try {
        $streams=@(
            @{reader=$process.StandardOutput;prefix=[Text.StringBuilder]::new();buffer=[char[]]::new(4096);truncated=$false},
            @{reader=$process.StandardError;prefix=[Text.StringBuilder]::new();buffer=[char[]]::new(4096);truncated=$false}
        )
        foreach($stream in $streams){
            $stream.task=$stream.reader.ReadAsync($stream.buffer,0,$stream.buffer.Length)
        }
        while($true){
            $pending=@($streams | Where-Object { $null -ne $_.task })
            if(!$pending.Count){break}
            $index=[Threading.Tasks.Task]::WaitAny([Threading.Tasks.Task[]]@($pending | ForEach-Object {$_.task}))
            $stream=$pending[$index]
            $count=$stream.task.GetAwaiter().GetResult()
            if(!$count){$stream.task=$null;continue}
            $retain=[Math]::Min($count,65536-$stream.prefix.Length)
            if($retain){$null=$stream.prefix.Append($stream.buffer,0,$retain)}
            if($retain -lt $count){$stream.truncated=$true}
            $stream.task=$stream.reader.ReadAsync($stream.buffer,0,$stream.buffer.Length)
        }
        $process.WaitForExit()
        $stdout=$streams[0].prefix.ToString()
        $stderr=$streams[1].prefix.ToString()
        $records=foreach($text in @($stdout,$stderr)){
            if($text.Length){$text.TrimEnd([char]10,[char]13) -split '\r?\n'}
        }
        return [pscustomobject]@{exit_code=$process.ExitCode;records=@($records);
            stdout=$stdout;
            truncated=($streams[0].truncated -or $streams[1].truncated)}
    } finally {$process.Dispose()}
}

function New-ChildFailureRecord([string]$Phase,[int]$ChildExitCode,[object[]]$Output,[string]$ConfigPin,[string]$CyclePin,[long]$SlotMs,[long]$ObservedMs,[bool]$CaptureTruncated=$false) {
    if($Phase -cnotin @('PLAN','LIVE') -or $ChildExitCode -eq 0 -or
        $ConfigPin -cnotmatch '^[a-f0-9]{64}$' -or $CyclePin -cnotmatch '^[a-f0-9]{64}$' -or
        $SlotMs -le 0 -or $SlotMs%900000L -ne 0 -or $ObservedMs -lt $SlotMs){throw 'LIVE_SERVICE_FAILURE_EVIDENCE_SCOPE'}
    $text=[Text.StringBuilder]::new();$truncated=$CaptureTruncated;$captured=0
    foreach($item in $Output){
        if($captured -ge 512 -or $text.Length -ge 65536){$truncated=$true;break}
        $line=[string]$item
        $remaining=65536-$text.Length
        if($line.Length+1 -gt $remaining){
            $null=$text.Append($line.Substring(0,[Math]::Min($line.Length,$remaining)))
            $truncated=$true;break
        }
        $null=$text.Append($line).Append("`n");$captured++
    }
    $bounded=$text.ToString();$exception='UNCLASSIFIED';$missing=$null
    $allowedModules=@('aql','aql.observation','aql.observation.contracts','aql.observation.prospective',
        'aql.journal','aql.journal.durable_journal','aql.storage','aql.storage.operational_store',
        'tools','tools.atlas_live_research_cycle','tools.atlas_ws_continuity','tools.atlas_single_receipt',
        'tools.atlas_single_receipt_runner','tools.atlas_ws_receive_diagnostics','tools.binance_live_feed.quota',
        'research_wp_r0','research_wp_r0.aql_factory_prospective_read_v1','websocket')
    $m=[regex]::Match($bounded,'(?m)(?:^|\s)(ModuleNotFoundError|ImportError|SyntaxError|ValueError|TimeoutError|ConnectionResetError|PermissionError|OSError|MemoryError):')
    if($m.Success){$exception=$m.Groups[1].Value}
    if($exception -ceq 'ModuleNotFoundError'){
        $m=[regex]::Match($bounded,'ModuleNotFoundError: No module named [''"]([A-Za-z_][A-Za-z0-9_.]{0,119})[''"]')
        if($m.Success -and $allowedModules -ccontains $m.Groups[1].Value){$missing=$m.Groups[1].Value}
        else{$missing='UNRECOGNIZED_MODULE'}
    }
    $hash=[Security.Cryptography.SHA256]::Create()
    try {$prefix=([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($bounded)))).Replace('-','').ToLowerInvariant()}
    finally{$hash.Dispose()}
    $body=[ordered]@{schema='atlas.ws.child-failure.v1';phase=$Phase;child_exit_code=$ChildExitCode;
        slot_ms=$SlotMs;observed_ms=$ObservedMs;config_sha256=$ConfigPin;cycle_sha256=$CyclePin;
        exception_class=$exception;missing_module=$missing;captured_lines=$captured;
        capture_utf16_units=$text.Length;capture_truncated=$truncated;
        digest_scope='BOUNDED_NORMALIZED_MERGED_STREAM_PREFIX';capture_sha256=$prefix;
        raw_output_retained=$false;historical_causality='NOT_INFERRED';orders=0;trading_authority='NONE'}
    $hash=[Security.Cryptography.SHA256]::Create()
    try {$seal=([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes(($body|ConvertTo-Json -Compress))))).Replace('-','').ToLowerInvariant()}
    finally{$hash.Dispose()}
    $body['sha256']=$seal
    return $body
}

function Save-ChildFailureRecord([string]$State,[string]$Phase,[int]$ChildExitCode,[object[]]$Output,[long]$SlotMs,[string]$Segments,[string]$CyclePath,[string]$ConfigSha256,[bool]$CaptureTruncated=$false) {
    $expected=[IO.Path]::GetFullPath((Join-Path $Segments ([string]$SlotMs)))
    if([IO.Path]::GetFullPath($State) -cne $expected){throw 'LIVE_SERVICE_FAILURE_EVIDENCE_PATH'}
    $cursor=[IO.DirectoryInfo]::new($expected)
    while($null -ne $cursor){
        if((Test-Path -LiteralPath $cursor.FullName) -and
            ((Get-Item -LiteralPath $cursor.FullName -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'LIVE_SERVICE_FAILURE_EVIDENCE_LINK'}
        $cursor=$cursor.Parent
    }
    $cyclePin=(Get-FileHash -LiteralPath $CyclePath -Algorithm SHA256).Hash.ToLowerInvariant()
    $record=New-ChildFailureRecord $Phase $ChildExitCode $Output $ConfigSha256 $cyclePin $SlotMs ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) $CaptureTruncated
    $null=[IO.Directory]::CreateDirectory($expected)
    $destination=Join-Path $expected ('child-failure-'+$Phase+'-'+$record.sha256+'.json')
    $bytes=[Text.Encoding]::UTF8.GetBytes(($record|ConvertTo-Json -Compress))
    if($bytes.Length -gt 8192){throw 'LIVE_SERVICE_FAILURE_EVIDENCE_BOUND'}
    $stream=[IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    try{$stream.Write($bytes,0,$bytes.Length);$stream.Flush($true)}finally{$stream.Dispose()}
    $readback=[IO.File]::ReadAllBytes($destination)
    if([Convert]::ToBase64String($readback) -cne [Convert]::ToBase64String($bytes)){throw 'LIVE_SERVICE_FAILURE_EVIDENCE_READBACK'}
}

Export-ModuleMember -Function Invoke-CapturedCycle,New-ChildFailureRecord,Save-ChildFailureRecord
