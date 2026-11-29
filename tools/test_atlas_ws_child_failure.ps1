# Offline schema and actual stderr capture; no task/source/service execution.
$ErrorActionPreference='Stop'
$script=Join-Path $PSScriptRoot 'atlas_live_research_service_windows.ps1'
$tokens=$null;$errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile($script,[ref]$tokens,[ref]$errors)
if($errors.Count){throw ($errors|Out-String)}
foreach($name in @('Invoke-CapturedCycle','New-ChildFailureRecord','Save-ChildFailureRecord')){
    $helper=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name},$true)
    if(!$helper){throw 'FAILURE_HELPER_MISSING'}
    . ([scriptblock]::Create($helper.Extent.Text))
}
$root=Join-Path ([IO.Path]::GetTempPath()) ('atlas-child-failure-'+[guid]::NewGuid().ToString('N'))
$segments=Join-Path $root 'segments';$null=New-Item -ItemType Directory -Path $segments
$cycle=Join-Path $root 'tools/atlas_live_research_cycle.py';$null=New-Item -ItemType Directory -Path (Split-Path -Parent $cycle)
[IO.File]::WriteAllText($cycle,'# generated code-only fixture')
$cfg=@{tree=$root};$ConfigSha256='a'*64
$slot=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds();$slot=$slot-($slot%900000L)
$state=Join-Path $segments ([string]$slot)
$python=(Get-Command python -ErrorAction Stop).Source
try{
    # A file keeps the fixture independent of PS5 and PS7 native argument quoting.
    $fixture=Join-Path $root 'fail_child.py'
    [IO.File]::WriteAllText($fixture,@'
import sys

sys.stderr.write("ModuleNotFoundError: No module named 'aql.observation'\n")
sys.exit(7)
'@)
    $capture=Invoke-CapturedCycle $python @('-B',$fixture)
    if($capture.exit_code -ne 7 -or @($capture.records).Count -eq 0){throw 'ORIGINAL_NATIVE_STDERR_EXIT_LOST'}
    $r=New-ChildFailureRecord 'LIVE' $capture.exit_code $capture.records ('a'*64) ('b'*64) $slot ($slot+1)
    if($r.exception_class -cne 'ModuleNotFoundError' -or $r.missing_module -cne 'aql.observation' -or
        $r.raw_output_retained -ne $false -or $r.historical_causality -cne 'NOT_INFERRED'){throw 'FAILURE_CLASSIFICATION_CHANGED'}
    $secret="Traceback PRIVATE_HOST_PATH_OR_SECRET"+('z'*70000)
    $large=New-ChildFailureRecord 'PLAN' 1 @($secret) ('a'*64) ('b'*64) $slot ($slot+1)
    $json=$large|ConvertTo-Json -Compress
    if(!$large.capture_truncated -or $large.capture_utf16_units -gt 65536 -or $json.Contains('PRIVATE_HOST_PATH_OR_SECRET') -or $json.Length -gt 8192){throw 'FAILURE_CAPTURE_UNBOUNDED_OR_RAW_LEAK'}
    Save-ChildFailureRecord $state 'LIVE' $capture.exit_code $capture.records $slot
    $files=@(Get-ChildItem -LiteralPath $state -Filter 'child-failure-LIVE-*.json' -File)
    if($files.Count -ne 1){throw 'FAILURE_ARTIFACT_NOT_DURABLE'}
    $saved=Get-Content -LiteralPath $files[0].FullName -Raw|ConvertFrom-Json
    if($saved.child_exit_code -ne 7 -or $saved.phase -cne 'LIVE' -or $saved.config_sha256 -cne $ConfigSha256){throw 'FAILURE_ARTIFACT_READBACK_MISMATCH'}
    if(Test-Path (Join-Path $root 'hold.json')){throw 'DIAGNOSTIC_TEST_CHANGED_HOLD'}
    [IO.File]::WriteAllText($fixture,@'
import sys

for index in range(128):
    sys.stdout.write("x" * 8192)
    sys.stdout.flush()
    sys.stderr.write("y" * 8192)
    sys.stderr.flush()
sys.exit(19)
'@)
    $flood=Invoke-CapturedCycle $python @('-B',$fixture)
    if($flood.exit_code -ne 19 -or !$flood.truncated -or
        $flood.stdout.Length -ne 65536 -or ($flood.records -join '').Length -ne 131072){
        throw 'CHILD_STREAM_FLOOD_BOUND_OR_EXIT'
    }
    $bounded=New-ChildFailureRecord 'LIVE' $flood.exit_code $flood.records ('a'*64) ('b'*64) $slot ($slot+1) $flood.truncated
    if(!$bounded.capture_truncated -or $bounded.capture_utf16_units -gt 65536){
        throw 'CHILD_STREAM_TRUNCATION_NOT_REPORTED'
    }
    Write-Output 'CHILD_FAILURE_EVIDENCE_OFFLINE_PASS'
}finally{
    if((Split-Path -Leaf $root) -match '^atlas-child-failure-[0-9a-f]{32}$'){Remove-Item -LiteralPath $root -Recurse -Force}
}

# The nonzero native exit above is an expected fixture outcome.
exit 0
