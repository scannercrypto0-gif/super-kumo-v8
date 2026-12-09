"""Run the pinned final rehearsal integrity check without opening the Warehouse."""

import argparse
import json
from pathlib import Path

from aql.research.btc_rehearsal_components import verify_components
from aql.research.btc_rehearsal_preflight_stages import _environment
from aql.research.btc_rehearsal_failures import now, retain_failure
from aql.research.btc_rehearsal_evidence import STAGES, verify_warehouse_attestations
from aql.research.btc_rehearsal_receipts import _read, _root, _verify_terminal, retain_stage
from aql.warehouse.storage import canonical, need, seal


def execute(plan_file, plan_pin):
    raw = _read(Path(plan_file))
    need(seal(raw) == plan_pin, 'REHEARSAL_FINAL_PLAN_PIN')
    plan = json.loads(raw)
    need(plan['run_mode'] == 'DIAGNOSTIC', 'REHEARSAL_RUN_MODE')
    started = now()
    try:
        return _execute(plan)
    except (Exception, KeyboardInterrupt) as error:
        retain_failure(plan['staging'], stage=STAGES[-1], run_id=plan['run_id'],
                       run_mode=plan['run_mode'], started_utc=started, error=error)
        raise


def _execute(plan):
    root = _root(plan['staging'])
    expected_files = {f'{index}.{suffix}' for index in range(7)
                      for suffix in ('output.json', 'receipt.json', 'log')}
    need({path.name for path in root.iterdir()} == expected_files, 'REHEARSAL_UNEXPECTED_STAGING_FILES')
    command = _read(Path(__file__))
    need(seal(command) == plan['command_sha256'], 'REHEARSAL_STAGE_COMMAND_PIN')
    _, unavailable = _verify_terminal(root, run_id=plan['run_id'], command_pins=plan['command_pins'],
                                     terminal_pin=plan['previous_receipt_sha256'],
                                     allow_unavailable=True, stages=STAGES[:-1], run_mode=plan['run_mode'])
    initial = json.loads(_read(root / '0.output.json'))
    current = _environment(plan['environment_plan'], root)
    need(initial == current, 'REHEARSAL_POSTCHECK_ENVIRONMENT')
    verify_components(plan['component_pins'], track_a_root=plan['track_a_root'],
                      track_a_head=plan['track_a_head'])
    verify_warehouse_attestations(plan['before'], plan['before_sha256'], plan['after'],
                                  plan['after_sha256'], integration_run_id=plan['run_id'],
                                  source_identity=plan['source_identity'])
    status = 'UNAVAILABLE' if unavailable else 'PASS'
    output = dict(status=status, before_sha256=plan['before_sha256'], after_sha256=plan['after_sha256'])
    return retain_stage(root, run_id=plan['run_id'], stage=STAGES[-1], command=command,
                        command_pin=plan['command_sha256'], previous_pin=plan['previous_receipt_sha256'],
                        output=output, log=canonical(output), status=status, run_mode=plan['run_mode'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    print(execute(args.plan, args.plan_sha256))


if __name__ == '__main__':
    main()
