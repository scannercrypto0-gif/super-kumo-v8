function Assert-AtlasPath([string]$Value) {
    if ($Value -notmatch '^E:[\\/]ATLAS[\\/]' -or
        $Value.Substring(2).Contains(':') -or
        ($Value -split '[\\/]') -match '^(\.\.|.*[. ]|.*~[0-9]+(\..*)?)$') {
        throw 'ATLAS_E_PATH_REQUIRED'
    }
    $path = [IO.Path]::GetFullPath($Value)
    for ($part = $path; $part; $part = [IO.Path]::GetDirectoryName($part)) {
        if ((Test-Path -LiteralPath $part) -and
            ((Get-Item -LiteralPath $part -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'ATLAS_REPARSE_PATH_DENIED'
        }
    }
    return $path
}

function Assert-AtlasRuntime([string]$Tools, [string]$Python, [string]$ExpectedHead,
                             [string]$PythonSha256, [string[]]$PathToCheck) {
    if ($ExpectedHead -cnotmatch '^[0-9a-f]{40}$' -or $PythonSha256 -notmatch '^[0-9a-f]{64}$') {
        throw 'ATLAS_RUNTIME_PINS_REQUIRED'
    }
    $Tools = Assert-AtlasPath $Tools
    if ($Tools -ne 'E:\ATLAS\super-kumo-v8\tools') { throw 'ATLAS_CHECKOUT_PATH_REQUIRED' }
    $Python = Assert-AtlasPath $Python
    if ((Get-FileHash -LiteralPath $Python -Algorithm SHA256).Hash -ne $PythonSha256) {
        throw 'ATLAS_PYTHON_HASH_MISMATCH'
    }
    $resolved = @($PathToCheck | ForEach-Object { Assert-AtlasPath $_ })
    $pathCheck = @'
from pathlib import Path
import sys

paths = [Path(value) for value in sys.argv[1:]]
if (paths[0] != Path(sys.executable) or paths[0] != Path(sys._base_executable)
    or any(path.drive.upper() != 'E:' or path.resolve(strict=False) != path for path in paths)):
    print('STOP ATLAS_REAL_PATH_REQUIRED')
    raise SystemExit(2)
'@
    & $Python -I -B -S -c $pathCheck $Python $Tools @resolved
    if ($LASTEXITCODE -ne 0) { throw 'ATLAS_REAL_PATH_REQUIRED' }

    if (Get-ChildItem Env:GIT_* -ErrorAction SilentlyContinue) { throw 'ATLAS_GIT_ENVIRONMENT_OVERRIDE' }
    $repo = Split-Path -Parent $Tools
    $root = & git --no-optional-locks -c core.fsmonitor=false -C $repo rev-parse --show-toplevel
    if ($LASTEXITCODE -ne 0 -or [IO.Path]::GetFullPath($root) -ne $repo) {
        throw 'ATLAS_CHECKOUT_ROOT_MISMATCH'
    }
    $head = & git --no-optional-locks -c core.fsmonitor=false -C $repo rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0 -or $head -cne $ExpectedHead) { throw 'ATLAS_CHECKOUT_HEAD_MISMATCH' }
    $index = & git --no-optional-locks -c core.fsmonitor=false -C $repo ls-files -v
    if ($LASTEXITCODE -ne 0 -or ($index -cmatch '^[a-zS] ')) { throw 'ATLAS_CHECKOUT_INDEX_FLAGS' }
    $status = & git --no-optional-locks -c core.fsmonitor=false -C $repo status --porcelain=v1 --untracked-files=all --ignored
    if ($LASTEXITCODE -ne 0 -or $status) { throw 'ATLAS_CHECKOUT_DIRTY' }
}
