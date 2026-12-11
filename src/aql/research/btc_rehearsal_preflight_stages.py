"""Pinned Stage 0 and Stage 1 commands for an isolated detached rehearsal."""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from aql.research.btc_rehearsal_components import verify_components
from aql.research.btc_rehearsal_failures import begin_stage, retain_failure
from aql.research.btc_rehearsal_evidence import SAFETY, STAGES, read_isolated_snapshot, verify_predecessor
from aql.research.btc_rehearsal_receipts import _read, _root, retain_stage
from aql.warehouse.storage import canonical, need, seal
from research_wp_r0.aql_warehouse_research_export_v1 import STEP, query_export


def _git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, check=True,
                          env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'}, timeout=10).stdout


def _identity(plan):
    repo = _root(plan['repository'])
    need(sys.version_info >= (3, 11) and platform.node() == plan['device']
         and repo == Path(_git(repo, 'rev-parse', '--show-toplevel').decode().strip())
         and _git(repo, 'rev-parse', 'HEAD').decode().strip() == plan['repo_head']
         and not _git(repo, 'status', '--porcelain=v1', '--untracked-files=all'),
         'REHEARSAL_ENVIRONMENT_IDENTITY')
    return repo


def _snapshot(plan):
    return read_isolated_snapshot(
        plan['snapshot_root'], original_root=plan['original_root'], staging_root=plan['staging'],
        snapshot_pin=plan['snapshot_sha256'], manifest=plan['export_manifest'],
        manifest_pin=plan['export_manifest_sha256'], source_identity=plan['source_identity'],
        start_ms=plan['start_ms'], end_ms=plan['end_ms'])


def _environment(plan, staging):
    _identity(plan)
    reserve = plan['disk_reserve_bytes']
    need(type(reserve) is int and reserve > 0 and shutil.disk_usage(staging).free >= reserve,
         'REHEARSAL_DISK_RESERVE')
    _snapshot(plan)
    return dict(schema='aql.rehearsal.environment.v1', **SAFETY, device=plan['device'],
                repo_head=plan['repo_head'], source_identity=plan['source_identity'],
                snapshot_root=plan['snapshot_root'], snapshot_sha256=plan['snapshot_sha256'],
                export_manifest_sha256=plan['export_manifest_sha256'],
                disk_reserve_bytes=reserve, python=list(sys.version_info[:3]))


def _data_gate(plan):
    snapshot_raw = _snapshot(plan)
    scope = plan['export_manifest']
    source = Path(plan['snapshot_root'])
    gap_raw = _read(source / 'gap-ledger.json')
    need(seal(gap_raw) == scope['gap_ledger_sha256'], 'REHEARSAL_GAP_LEDGER_PIN')
    ledger = json.loads(gap_raw)
    warmup, start, end = (plan[key] for key in ('warmup_start_ms', 'start_ms', 'end_ms'))
    need(type(warmup) is int and 0 <= warmup <= start and warmup % STEP == 0,
         'REHEARSAL_WARMUP_SCOPE')
    need(ledger['schema'] == 'aql.warehouse.gap-registry.v1' and ledger['symbol'] == 'BTCUSDT'
         and ledger['interval'] == '1m' and ledger['start_ms'] <= warmup <= start < end <= ledger['end_ms']
         and all(type(ledger.get(key)) is type(value) and ledger[key] == value
                 for key, value in SAFETY.items() if key != 'holdout_start_ms')
         and not any(gap['start_ms'] < end and gap['end_ms'] > warmup for gap in ledger['gaps']),
         'REHEARSAL_GAP_LEDGER_SCOPE')
    cutoff = plan['cutoff_ms']
    need(type(cutoff) is int and end <= cutoff < SAFETY['holdout_start_ms'], 'REHEARSAL_CUTOFF')
    query = query_export(source / 'snapshot.json', expected_sha256=plan['snapshot_sha256'],
                         max_end_ms=end)
    need(query['start_ms'] == warmup and query['end_exclusive_ms'] == end
         and query['decision_cutoff_ms'] == cutoff and query['dataset_id'] == scope['source_identity']
         and query['manifest_integrity_sha256'] == plan['registry_sha256'],
         'REHEARSAL_DATA_SCOPE_PIN')
    bars = query['bars']
    decisions = [bar for bar in bars if bar['bar_open_ms'] >= start]
    need(len(decisions) == 2880, 'REHEARSAL_WINDOW_COVERAGE')
    evaluation = query
    evaluation_pin = plan['snapshot_sha256']
    evaluation_name = 'snapshot.json'
    if warmup < start:
        full = json.loads(snapshot_raw)
        projected = dict(full, requested_window=[start, end],
                         bars=[bar for bar in full['bars'] if bar['open_ms'] >= start])
        evaluation_name = 'evaluation.json'
        evaluation_raw = _read(source / evaluation_name)
        need(evaluation_raw == canonical(projected), 'REHEARSAL_EVALUATION_PROJECTION')
        evaluation_pin = seal(evaluation_raw)
        evaluation = query_export(source / evaluation_name, expected_sha256=evaluation_pin, max_end_ms=end)
    return dict(schema='aql.rehearsal.data-gate.v1', **SAFETY, query_sha256=query['query_sha256'],
                snapshot_sha256=plan['snapshot_sha256'], evaluation_snapshot_name=evaluation_name,
                evaluation_snapshot_sha256=evaluation_pin, evaluation_query_sha256=evaluation['query_sha256'],
                warmup_interval_count=len(bars) - len(decisions), gap_ledger_sha256=scope['gap_ledger_sha256'],
                window=[start, end], cutoff_ms=cutoff, warmup=[warmup, start],
                observed_interval_opens_sha256=seal(canonical([bar['bar_open_ms'] for bar in decisions])),
                expected_interval_count=2880, observed_interval_count=len(decisions),
                missing_historical_availability_count=sum(bar['historical_known_at_ms'] is None
                                                          for bar in decisions))


def execute(stage, plan_file, plan_pin):
    raw = _read(Path(plan_file))
    need(seal(raw) == plan_pin, 'REHEARSAL_PREFLIGHT_PLAN_PIN')
    plan = json.loads(raw)
    need(plan['run_mode'] in ('DIAGNOSTIC', 'POSITIVE_FIXTURE'), 'REHEARSAL_RUN_MODE')
    need(stage in STAGES[:2] and plan['stage'] == stage, 'REHEARSAL_STAGE_SCOPE')
    started = begin_stage(plan['staging'], stage=stage, run_id=plan['run_id'],
                          run_mode=plan['run_mode'], plan_pin=plan_pin)
    try:
        return _execute(stage, plan)
    except (Exception, KeyboardInterrupt) as error:
        retain_failure(plan['staging'], stage=stage, run_id=plan['run_id'],
                       run_mode=plan['run_mode'], started_utc=started, error=error)
        raise


def _execute(stage, plan):
    command = _read(Path(__file__))
    need(seal(command) == plan['command_sha256'], 'REHEARSAL_STAGE_COMMAND_PIN')
    staging = _root(plan['staging'])
    previous_pin = plan.get('previous_receipt_sha256')
    status = 'PASS'
    if stage == STAGES[0]:
        verify_predecessor(stage, integration_run_id=plan['run_id'], receipt_pin=previous_pin)
    else:
        raw_parent = _read(staging / '0.receipt.json')
        need(seal(raw_parent) == previous_pin, 'REHEARSAL_PREDECESSOR_PIN')
        parent = json.loads(raw_parent)
        need(parent.get('run_mode') == plan['run_mode'], 'REHEARSAL_RUN_MODE')
        verify_predecessor(stage, integration_run_id=plan['run_id'], receipt_pin=previous_pin,
                           receipt=parent, command_pin=plan['previous_command_sha256'])
        raw_output = _read(staging / '0.output.json')
        need(seal(raw_output) == parent['output_sha256']
             and seal(_read(staging / '0.log')) == parent['log_sha256'],
             'REHEARSAL_PREDECESSOR_PIN')
        attestation = json.loads(raw_output)
        need(all(attestation[key] == plan[key] for key in (
            'source_identity', 'snapshot_root', 'snapshot_sha256', 'export_manifest_sha256',
        )), 'REHEARSAL_SNAPSHOT_SUBSTITUTION')

    def retain(output, state):
        return retain_stage(staging, run_id=plan['run_id'], stage=stage, command=command,
                            command_pin=plan['command_sha256'], previous_pin=previous_pin,
                            output=output, log=canonical(dict(stage=stage, status=state)), status=state, run_mode=plan['run_mode'])

    try:
        verify_components(plan['component_pins'], track_a_root=plan['track_a_root'],
                          track_a_head=plan['track_a_head'])
        output = _environment(plan, staging) if stage == STAGES[0] else _data_gate(plan)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        retain({'reason': 'REHEARSAL_PREFLIGHT_REFUSED'}, 'REFUSED')
        raise
    return retain(output, status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=STAGES[:2])
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    print(execute(args.stage, args.plan, args.plan_sha256))


if __name__ == '__main__':
    main()
