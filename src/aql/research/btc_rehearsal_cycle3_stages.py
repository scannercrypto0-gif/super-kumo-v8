"""Separately invoke the Cycle 3 diagnostic stages of a rehearsal."""

import argparse
import json
from pathlib import Path

from aql.research.btc_rehearsal_components import verify_components
from aql.research.btc_rehearsal_failures import now, retain_failure
from aql.research.btc_rehearsal_evidence import STAGES, verify_predecessor
from aql.research.btc_rehearsal_receipts import _read, _root, retain_stage
from aql.research.btc_rehearsal_track_a import verify_cycle3_chain
from aql.warehouse.storage import canonical, need, seal

DIAGNOSTIC_STAGES = STAGES[2:7]


def _document(path, pin):
    raw = _read(path)
    need(seal(raw) == pin, 'REHEARSAL_INPUT_PIN')
    return json.loads(raw)


def execute(stage, plan_path, plan_pin):
    """Process one stage using the same reviewed Track A package for replay."""
    need(stage in DIAGNOSTIC_STAGES, 'REHEARSAL_STAGE_SCOPE')
    plan = _document(Path(plan_path), plan_pin)
    need(plan['run_mode'] == 'DIAGNOSTIC', 'REHEARSAL_RUN_MODE')
    need(plan['stage'] == stage, 'REHEARSAL_STAGE_CODE_PIN')
    started = now()
    try:
        return _execute(stage, plan)
    except (Exception, KeyboardInterrupt) as error:
        retain_failure(plan['staging'], stage=stage, run_id=plan['run_id'],
                       run_mode=plan['run_mode'], started_utc=started, error=error)
        raise


def _execute(stage, plan):
    verify_components(plan['component_pins'], track_a_root=plan['track_a_root'],
                      track_a_head=plan['track_a_head'])
    from aql.research import cycle3_offline

    root = _root(plan['staging'])
    read_only = _root(plan['snapshot_root'])
    original = Path(plan['original_root'])
    need(original.is_absolute() and '..' not in original.parts
         and all(not a.is_relative_to(b) and not b.is_relative_to(a)
                 for a, b in ((root, read_only), (root, original), (read_only, original))),
         'REHEARSAL_ISOLATION_OVERLAP')
    command = _read(Path(__file__))
    need(seal(command) == plan['command_sha256'], 'REHEARSAL_STAGE_COMMAND_PIN')
    index = STAGES.index(stage)
    prior_pin = plan['previous_receipt_sha256']
    prior = _document(root / f'{index - 1}.receipt.json', prior_pin)
    if index <= 3:
        verify_predecessor(stage, integration_run_id=plan['run_id'], receipt=prior,
                           receipt_pin=prior_pin, command_pin=plan['previous_command_sha256'])
    else:
        need(prior['stage_id'] == STAGES[index - 1] and prior['integration_run_id'] == plan['run_id']
             and prior['command_sha256'] == plan['previous_command_sha256']
             and prior['status'] == 'UNAVAILABLE', 'REHEARSAL_DIAGNOSTIC_PREDECESSOR')
    _document(root / f'{index - 1}.output.json', prior['output_sha256'])
    need(seal(_read(root / f'{index - 1}.log')) == prior['log_sha256'], 'REHEARSAL_INPUT_PIN')

    def staged(position):
        return _document(root / f'{position}.output.json', plan['stage_output_pins'][str(position)])

    authority_file = read_only / 'authority.json'
    kwargs = dict(authority_sha256=plan['authority_sha256'],
                  opportunity_file=read_only / 'opportunity.json', opportunity_pin=plan['opportunity_sha256'])
    gate = staged(1)
    authority = _document(authority_file, plan['authority_sha256'])
    need(gate.get('schema') == 'aql.rehearsal.data-gate.v1'
         and gate['evaluation_snapshot_sha256'] == authority['source_bytes_sha256']
         and gate['evaluation_query_sha256'] == authority['query_sha256']
         and gate['cutoff_ms'] == authority['cutoff_ms']
         and gate['window'][0] == authority['start_ms']
         and gate['window'][1] == authority['end_ms'], 'REHEARSAL_DATA_GATE_BINDING')
    name = gate['evaluation_snapshot_name']
    need(name in ('snapshot.json', 'evaluation.json'), 'REHEARSAL_SNAPSHOT_SCOPE')
    snapshot = read_only / name
    status = 'UNAVAILABLE'
    try:
        if index == 2:
            output = cycle3_offline.commit_detached_census(snapshot, authority_file, **kwargs)
            status = 'PASS'  # Census commitment succeeded; decision availability is still unproven.
        else:
            census = staged(2)
            kwargs.update(definition=_document(read_only / 'strategy.json', plan['definition_sha256']),
                          census=census, census_pin=plan['stage_output_pins']['2'])
            if index == 3:
                output = cycle3_offline.run_adapter(snapshot, authority_file, **kwargs)
            elif index == 4:
                output = cycle3_offline.verify_unavailable_handoff(staged(3), snapshot, authority_file, **kwargs)
            elif index == 5:
                adapter, factory = staged(3), staged(4)
                output = cycle3_offline.reconcile_detached_census(
                    snapshot, authority_file, **{key: value for key, value in kwargs.items() if key != 'definition'})
                need(factory['adapter_receipt_sha256'] == seal(canonical(adapter))
                     and factory['census_sha256'] == output['census_sha256']
                     and factory['opportunity_definition_sha256'] == output['definition_sha256']
                     and factory['disposition'] == 'REFUSE_EVALUATION',
                     'REHEARSAL_RECONCILIATION_FACTORY_BINDING')
                output = dict(output, coverage_status=output['status'], status='UNAVAILABLE')
            else:
                adapter, factory = staged(3), staged(4)
                coverage = staged(5)
                need(coverage['census_sha256'] == kwargs['census_pin']
                     and coverage['status'] == 'UNAVAILABLE', 'REHEARSAL_RECONCILIATION_BINDING')
                manifest = cycle3_offline.research_run_manifest(
                    adapter, factory, run_id=plan['run_id'], started_utc=plan['started_utc'],
                    ended_utc=plan['ended_utc'])
                verify_cycle3_chain(adapter, plan['stage_output_pins']['3'], factory,
                                    plan['stage_output_pins']['4'], manifest, seal(canonical(manifest)),
                                    expected_authority_pin=kwargs['authority_sha256'],
                                    expected_census_pin=kwargs['census_pin'], expected_run_id=plan['run_id'])
                manifest['data_conditions']['warmup'] = dict(
                    window=gate['warmup'], interval_count=gate['warmup_interval_count'],
                    included_in_decision_population=False)
                manifest['evidence']['reconciliation_sha256'] = plan['stage_output_pins']['5']
                output = manifest
    except (ValueError, OSError):
        status, output = 'REFUSED', {'reason': 'REHEARSAL_CYCLE3_STAGE_REFUSED'}
        retain_stage(root, run_id=plan['run_id'], stage=stage, command=command,
                     command_pin=plan['command_sha256'], previous_pin=prior_pin,
                     output=output, log=canonical(output), status=status, run_mode=plan['run_mode'])
        raise
    return retain_stage(root, run_id=plan['run_id'], stage=stage, command=command,
                        command_pin=plan['command_sha256'], previous_pin=prior_pin,
                        output=output, log=canonical(dict(stage=stage, status=status)), status=status, run_mode=plan['run_mode'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=DIAGNOSTIC_STAGES)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    print(execute(args.stage, args.plan, args.plan_sha256))


if __name__ == '__main__':
    main()
