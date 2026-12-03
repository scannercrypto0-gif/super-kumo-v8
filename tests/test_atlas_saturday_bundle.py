"""Inspect the owner launcher and exercise its step handling offline."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'ATLAS-SATURDAY-BUNDLE.ps1'


def test_saturday_bundle_has_only_opt_in_network_steps():
    text = SCRIPT.read_text()
    assert 'STOP E_DRIVE_MISSING' in text
    assert not re.search(r'(?i)[cd]:[\\/]', text)
    assert 'ATLAS-WAREHOUSE-ONE-SHOT.ps1' not in text
    assert 'NO_STEPS_SELECTED' in text
    assert 'saturday-summary-' in text
    assert re.findall(r"^    Invoke-Step '([^']+)'", text, re.M) == [
        'preflight', 'nine-eth-trial', 'nine-eth-full', 'nine-continue', 'research-backtest', 'fred-capture',
    ]
    for name in ('NineTrial', 'NineFullEth', 'NineContinue', 'CapturePublicFred'):
        assert f'[switch]${name}' in text and f'(-not ${name})' in text
    assert '--capture-public-fred' in text
    runtime = SCRIPT.with_name('atlas-owner-runtime.ps1').read_text()
    assert 'path.resolve(strict=False) != path' in runtime
    assert 'Get-FileHash -LiteralPath $Python' in runtime
    assert 'status --porcelain=v1 --untracked-files=all --ignored' in runtime
    assert text.index('Assert-AtlasRuntime $tools') < text.index('New-Item')
    assert text.index('SELECT_ONE_NINE_COIN_PHASE') < text.index('New-Item')
    assert 'ETH_FULL_HISTORY_BLOCKED_2017_09_GAP' not in text
    assert text.index("throw 'PREFLIGHT_BASE_REQUIREMENTS'") < text.index('New-Item')
    for step in ('trial', 'full-eth', 'continue', 'fred', 'backtest'):
        assert f"@('--step', '{step}')" in text


def test_real_powershell_step_propagates_exit_and_stops_later_steps():
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if shell is None:
        pytest.skip('PowerShell is unavailable for the synthetic child process test')
    text = SCRIPT.read_text()
    begin, end = text.index('$results ='), text.index('$previous =')
    result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command',
                             text[begin:end] + """
Invoke-Step 'skip' $true { throw 'unexpected' }
Invoke-Step 'child' $false { & $env:ATLAS_FIXTURE_PYTHON -I -B -c "print('STOP fixture'); raise SystemExit(2)" }
Invoke-Step 'next' $false { Write-Output 'unexpected' }
if ($results['child'] -ne 'FAIL' -or $results['next'] -ne 'NOT_RUN_AFTER_FAILURE') { exit 3 }
"""], capture_output=True, text=True, check=True,
                            env=dict(os.environ, ATLAS_FIXTURE_PYTHON=sys.executable))
    assert 'STOP fixture' in result.stdout
    assert 'FAIL child CHILD_EXIT_2' in result.stdout
    assert 'unexpected' not in result.stdout
