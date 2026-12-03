"""Static inspection of the owner launcher; no production step is executed."""

from pathlib import Path
import re

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'ATLAS-SATURDAY-BUNDLE.ps1'


def test_saturday_bundle_limits_paths_and_declares_step_order():
    text = SCRIPT.read_text()
    assert "STOP E_DRIVE_MISSING" in text
    assert not re.search(r'(?i)[cd]:[\\/]', text)
    assert r'E:\ATLAS\reports\saturday-summary.json' in text
    assert re.findall(r"^    Invoke-Step '([^']+)'", text, re.M) == [
        'preflight', 'warehouse-top-up', 'research-backtest', 'fred-capture',
    ]
    commands = re.findall(r"^        .*\(Join-Path \$tools '([^']+)'\)", text, re.M)
    assert commands == ['atlas_preflight.py', 'ATLAS-WAREHOUSE-ONE-SHOT.ps1', 'btc_research_backtest.py',
                        'run_btc_market_state.ps1']
    assert '-Mode Backfill' in text and '-CapturePublicFred' in text
    assert not re.search(r'https?://|Invoke-WebRequest|Invoke-RestMethod|\bcurl\b', text)
    assert all(f'$Skip{name}' in text for name in ('TopUp', 'Backtest', 'Fred'))
    assert 'NOT_RUN_AFTER_FAILURE' in text
