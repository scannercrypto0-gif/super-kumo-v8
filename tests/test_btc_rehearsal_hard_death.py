"""Prove crash evidence survives an interpreter exiting without cleanup."""

import json
import subprocess
import sys

import pytest

from aql.research.btc_rehearsal_failures import begin_stage


def test_hard_death_creates_failure_manifest_on_reentry(tmp_path):
    script = """
import os
import sys
from pathlib import Path
from aql.research.btc_rehearsal_failures import begin_stage
root = Path(sys.argv[1])
begin_stage(root, stage='verify-factory', run_id='death-fixture',
            run_mode='POSITIVE_FIXTURE', plan_pin='a' * 64)
with (root / '4.log').open('xb') as log:
    log.write(b'partial log fixture')
    log.flush()
    os.fsync(log.fileno())
os._exit(41)
"""
    process = subprocess.run([sys.executable, '-B', '-c', script, str(tmp_path)])
    assert process.returncode == 41
    with pytest.raises(RuntimeError, match='INTERRUPTED_WITHOUT_RECEIPT'):
        begin_stage(tmp_path, stage='verify-factory', run_id='death-fixture',
                    run_mode='POSITIVE_FIXTURE', plan_pin='a' * 64)
    failure = json.loads((tmp_path / '4.failure.json').read_bytes())
    assert failure['exception_type'] == 'RuntimeError'
    assert set(failure['available_evidence']) == {'4.active.json', '4.log'}
    assert (tmp_path / '4.log').read_bytes() == b'partial log fixture'
    assert not (tmp_path / '4.receipt.json').exists()
    assert not (tmp_path / 'completion.json').exists()
