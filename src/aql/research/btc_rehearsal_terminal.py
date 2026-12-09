"""Publish a rehearsal terminal record from an independently pinned plan."""

import argparse
import json
from pathlib import Path

from aql.research.btc_rehearsal_receipts import _read, publish_completion, publish_unavailable
from aql.warehouse.storage import need, seal


def publish(plan_path, plan_pin):
    raw = _read(Path(plan_path))
    need(seal(raw) == plan_pin, 'REHEARSAL_TERMINAL_PLAN_PIN')
    plan = json.loads(raw)
    need(type(plan) is dict and set(plan) == {
        'schema', 'staging', 'run_id', 'command_pins', 'terminal_pin', 'outcome', 'run_mode',
    } and plan['schema'] == 'aql.rehearsal.terminal-plan.v1', 'REHEARSAL_TERMINAL_PLAN')
    publishers = {'PASS': publish_completion, 'UNAVAILABLE': publish_unavailable}
    need(type(plan['outcome']) is str and plan['outcome'] in publishers, 'REHEARSAL_TERMINAL_OUTCOME')
    need((plan['run_mode'], plan['outcome']) in (
        ('POSITIVE_FIXTURE', 'PASS'), ('DIAGNOSTIC', 'UNAVAILABLE'),
    ), 'REHEARSAL_RUN_MODE')
    return publishers[plan['outcome']](plan['staging'], run_id=plan['run_id'],
                                       command_pins=plan['command_pins'], terminal_pin=plan['terminal_pin'],
                                       run_mode=plan['run_mode'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    print(publish(args.plan, args.plan_sha256))


if __name__ == '__main__':
    main()
