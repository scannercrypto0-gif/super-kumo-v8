"""Cross-track fixture tests with the Track A checkout supplied explicitly."""

import importlib
import json
import os
import platform
import subprocess
from pathlib import Path

import pytest

from aql.research.btc_rehearsal_cycle3_stages import execute
from aql.research.btc_rehearsal_evidence import STAGES
from aql.warehouse.storage import canonical, seal


@pytest.mark.parametrize('drill', ('linked', 'wrong-command', 'wrong-strategy', 'tampered-output', 'missing-snapshot', 'wrong-cutoff', 'tampered-ledger', 'duplicate-census', 'extra-census',
                                    'interrupted-after-factory', 'warmup', 'warmup-projection-substitution', 'wrong-source-scope', 'corrupt-snapshot',
                                    'component-pin', 'dirty-postcheck', 'positive', 'positive-mode-substitution', 'transitive-origin-substitution', 'positive-tampered-after-final', 'positive-engine-evidence-substitution'))
def test_detached_stage_chain(tmp_path, monkeypatch, request, drill):
    import aql.research

    checkout = request.config.getoption('--cycle3-checkout') or os.getenv('AQL_CYCLE3_FIXTURE_CHECKOUT')
    if not checkout:
        pytest.skip('Cross-track fixture requires a separate Track A checkout')
    checkout = Path(checkout).resolve(strict=True)
    expected = '0478268d70db2d9a59f5770cd91efa30c1a6654d'
    actual = subprocess.run(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], check=True,
                            capture_output=True, text=True).stdout.strip()
    assert actual == expected, 'Track A fixture checkout differs from the reviewed dependency'
    dirty = subprocess.run(['git', '-C', str(checkout), 'status', '--porcelain', '--untracked-files=all'],
                           check=True, capture_output=True).stdout
    assert not dirty, 'Track A fixture checkout must be clean'
    monkeypatch.setattr(aql.research, '__path__', [*aql.research.__path__,
                        str(Path(checkout) / 'src/aql/research')])
    from aql.research import btc_rehearsal_cycle3_stages, cycle3_offline
    from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory
    from research_wp_r0.aql_warehouse_research_export_v1 import query_export
    from research_wp_r0.aql_archive_custody_bridge_v1 import digest
    from aql.research import btc_rehearsal_preflight_stages as preflight
    from tools.scanner_strategy_f import research_strategy_plugin as scanner

    staging, snapshot = tmp_path / 'stage', tmp_path / 'snapshot'
    staging.mkdir()
    snapshot.mkdir()
    def sealed(body, field):
        return dict(body, **{field: digest(body)})

    warmup = 0
    start = 86_400_000 if drill.startswith('warmup') else 0
    end = start + 30 * 86_400_000
    cutoff = end + 1
    registry = sealed(dict(schema='aql.warehouse.registry-snapshot.v1',
                           source_class='RETROSPECTIVE_NON_PIT', trading_authority='NONE',
                           covered_intervals=[[warmup, end]]), 'snapshot_sha256')
    bars = [sealed(dict(schema='aql.research.finalized-timeframe.v1',
                        source_class='RETROSPECTIVE_NON_PIT', symbol='BTCUSDT', interval='15m',
                        open_ms=opened, close_exclusive_ms=opened + 900_000, available_at_ms=cutoff,
                        constituent_count=15, constituent_sha256=['a' * 64] * 15,
                        trading_authority='NONE', pit_oos='NOT_ATTESTED',
                        o='1', h='1', l='1', c='1', v='1'), 'sha256')
            for opened in range(warmup, end, 900_000)]
    export = snapshot / 'snapshot.json'
    full = dict(bars=bars, registry=registry, requested_window=[warmup, end], cutoff_ms=cutoff)
    mode = 'POSITIVE_FIXTURE' if drill.startswith('positive') else 'DIAGNOSTIC'
    if mode == 'POSITIVE_FIXTURE':
        from aql.research.cycle3_positive_fixture import fixture_material

        raw, witness = fixture_material(start, end, cutoff)
        (snapshot / 'fixture-clock.json').write_bytes(witness)
        full = json.loads(raw)
        registry = full['registry']
    else:
        witness = b''
    export.write_bytes(canonical(full))
    export_pin = seal(export.read_bytes())
    evaluation = export
    if start > warmup:
        evaluation = snapshot / 'evaluation.json'
        evaluation.write_bytes(canonical(dict(full, requested_window=[start, end],
                                              bars=[bar for bar in bars if bar['open_ms'] >= start])))
    evaluation_pin = seal(evaluation.read_bytes())
    query = query_export(evaluation, expected_sha256=evaluation_pin, max_end_ms=1795392000000)
    ledger = canonical(dict(schema='aql.warehouse.gap-registry.v1', interval='1m',
                            symbol='BTCUSDT', start_ms=warmup, end_ms=end, gaps=[],
                            orders=0, trading_authority='NONE'))
    (snapshot / 'gap-ledger.json').write_bytes(ledger)
    export_manifest = dict(schema='aql.rehearsal.snapshot-export.v1', symbol='BTCUSDT',
                           interval='15m', source_identity=query['dataset_id'], snapshot_sha256=export_pin,
                           start_ms=start, end_ms=end, gap_ledger_sha256=seal(ledger))
    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True).stdout

    git('init')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '--allow-empty', '-m', 'fixture')
    repo_head = git('rev-parse', 'HEAD').decode().strip()
    definition = json.loads(Path('tools/strategy_service_offline/fixtures/strategies.json')
                            .read_bytes())[0]['payload']['definition']
    plugin = scanner.register_strategy_plugin(
        definition, config_digest=scanner.manual_config_digest(definition))
    policy = scanner.research_signal_policy(source_class='TEST_ONLY' if mode == 'POSITIVE_FIXTURE' else 'OWNER_LOCAL_RECOVERY_DIAGNOSTIC')
    factory_pins = dict(strategy_definition_sha256=plugin['payload']['definition_digest'],
                        strategy_plugin_sha256=plugin['sha256'], config_sha256=plugin['payload']['config_digest'],
                        scanner_evaluator_code_sha256=scanner._code_sha(), scanner_policy_sha256=policy['sha256'],
                        factory_code_sha256=seal(Path(factory.__file__).read_bytes()))
    authority = dict(schema='aql.cycle3.source-authority.v1', source_bytes_sha256=evaluation_pin,
                     registry_sha256=query['manifest_integrity_sha256'], dataset_id=query['dataset_id'],
                     source_version=1, query_sha256=query['query_sha256'], symbol='BTCUSDT',
                     interval='15m', start_ms=start, end_ms=end, cutoff_ms=cutoff,
                     factory_pins=factory_pins)
    if drill == 'wrong-source-scope':
        authority['symbol'] = 'ETHUSDT'
    if drill == 'wrong-strategy':
        factory_pins['strategy_plugin_sha256'] = 'f' * 64
    (snapshot / 'authority.json').write_bytes(canonical(authority))
    (snapshot / 'strategy.json').write_bytes(canonical(definition))
    opportunity = dict(schema='aql.cycle3.opportunity-definition.v1', start_ms=start, end_ms=end,
                       warmup_start_ms=start, decision_delay_ms=0, directions=['LONG'])
    (snapshot / 'opportunity.json').write_bytes(canonical(opportunity))
    from aql.research.btc_rehearsal_components import COMPONENTS

    component_pins = {}
    for module_name in COMPONENTS:
        module_path = Path(importlib.util.find_spec(module_name).origin)
        component_pins[module_name] = dict(path=str(module_path), sha256=seal(module_path.read_bytes()))
    command = Path(btc_rehearsal_cycle3_stages.__file__).read_bytes()
    command_pin = seal(command)
    preflight_pin = seal(Path(preflight.__file__).read_bytes())
    previous, outputs = None, {}
    plan_path = tmp_path / 'plan.json'
    for index, stage in enumerate(STAGES[:7]):
        if index < 2:
            preflight_plan = dict(stage=stage, run_mode=mode, staging=str(staging), snapshot_root=str(snapshot),
                                  original_root=str(tmp_path / 'unused-owner-path'), run_id='fixture',
                                  command_sha256=preflight_pin, previous_receipt_sha256=previous,
                                  previous_command_sha256=preflight_pin, repository=str(repo),
                                  component_pins=component_pins, track_a_root=str(checkout), track_a_head=expected,
                                  device=platform.node(), repo_head=repo_head, disk_reserve_bytes=1,
                                  source_identity=query['dataset_id'], snapshot_sha256=export_pin,
                                  export_manifest=export_manifest,
                                  export_manifest_sha256=seal(canonical(export_manifest)),
                                  registry_sha256=registry['snapshot_sha256'],
                                  start_ms=start, end_ms=end, warmup_start_ms=warmup, cutoff_ms=cutoff)
            failure = None
            if index == 0 and drill == 'missing-snapshot':
                export.unlink()
                failure = 'SNAPSHOT_MISSING_OR_CHANGED'
            if index == 0 and drill == 'corrupt-snapshot':
                export.write_bytes(export.read_bytes() + b'x')
                failure = 'SNAPSHOT_MISSING_OR_CHANGED'
            if index == 1 and drill == 'wrong-cutoff':
                preflight_plan['cutoff_ms'] = cutoff + 1
                failure = 'DATA_SCOPE_PIN'
            if index == 1 and drill == 'tampered-ledger':
                (snapshot / 'gap-ledger.json').write_bytes(b'{}')
                failure = 'GAP_LEDGER_PIN'
            if index == 1 and drill == 'warmup-projection-substitution':
                evaluation.write_bytes(evaluation.read_bytes() + b' ')
                failure = 'EVALUATION_PROJECTION'
            plan_path.write_bytes(canonical(preflight_plan))
            if failure:
                with pytest.raises(ValueError, match=failure):
                    preflight.execute(stage, plan_path, seal(canonical(preflight_plan)))
                assert json.loads((staging / f'{index}.receipt.json').read_bytes())['status'] == 'REFUSED'
                assert not (staging / 'completion.json').exists()
                return
            if index == 0:
                environment_plan = dict(preflight_plan)
            previous = preflight.execute(stage, plan_path, seal(canonical(preflight_plan)))
            outputs[str(index)] = seal((staging / f'{index}.output.json').read_bytes())
            continue
        plan = dict(stage=stage, run_mode=mode, staging=str(staging), snapshot_root=str(snapshot),
                    original_root=str(tmp_path / 'unused-owner-path'), run_id='fixture',
                    authority_sha256=seal(canonical(authority)), definition_sha256=seal(canonical(definition)),
                    command_sha256=command_pin, previous_receipt_sha256=previous,
                    previous_command_sha256=preflight_pin if index == 2 else command_pin, stage_output_pins=outputs,
                    component_pins=component_pins, track_a_root=str(checkout), track_a_head=expected, opportunity_sha256=seal(canonical(opportunity)),
                    fixture_witness_sha256=seal(witness),
                    started_utc='2026-12-09T00:00:00Z', ended_utc='2026-12-09T00:00:01Z')
        if drill == 'transitive-origin-substitution' and index == 2:
            from research_wp_r0 import offline_input_audit

            substituted = tmp_path / 'substitute.py'
            substituted.write_bytes(Path(offline_input_audit.__file__).read_bytes())
            monkeypatch.setattr(offline_input_audit, '__file__', str(substituted))
        if drill == 'positive-engine-evidence-substitution' and index == 6:
            output_path = staging / '5.output.json'
            substituted = json.loads(output_path.read_bytes())
            records = substituted['retained_engine_evidence']['objects']
            next(record for record in records.values() if 'engine' in record)['engine']['factory_event_sha256'] = '0' * 64
            output_path.write_bytes(canonical(substituted))
            outputs['5'] = seal(output_path.read_bytes())
            prior_path = staging / '5.receipt.json'
            prior = json.loads(prior_path.read_bytes())
            prior['output_sha256'] = outputs['5']
            prior_path.write_bytes(canonical(prior))
            plan['previous_receipt_sha256'] = seal(prior_path.read_bytes())
        if drill == 'component-pin' and index == 2:
            plan['component_pins'] = dict(component_pins, **{
                'aql.research.cycle3_census': component_pins['aql.research.cycle3_census'] | {'sha256': '0' * 64}})
        if drill == 'positive-mode-substitution' and index == 3:
            plan['run_mode'] = 'DIAGNOSTIC'
        if drill == 'wrong-command' and index == 2:
            plan['command_sha256'] = '0' * 64
        if drill == 'tampered-output' and index == 4:
            (staging / '3.output.json').write_bytes(b'{}')
        if drill in ('duplicate-census', 'extra-census') and index == 3:
            output_path = staging / '2.output.json'
            altered = json.loads(output_path.read_bytes())
            extra = {'opportunity_id': 'a' * 64}
            altered['opportunities'] = [extra, extra] if drill == 'duplicate-census' else [extra]
            output_path.write_bytes(canonical(altered))
            outputs['2'] = seal(output_path.read_bytes())
            parent_path = staging / '2.receipt.json'
            parent = json.loads(parent_path.read_bytes())
            parent['output_sha256'] = outputs['2']
            parent_path.write_bytes(canonical(parent))
            plan['previous_receipt_sha256'] = seal(parent_path.read_bytes())
        if drill == 'interrupted-after-factory' and index == 5:
            assert json.loads((staging / '4.output.json').read_bytes())['disposition'] == 'REFUSE_EVALUATION'
            assert (staging / '4.log').is_file()
            assert not (staging / '5.receipt.json').exists()
            assert not (staging / 'completion.json').exists()
            return
        plan_path.write_bytes(canonical(plan))
        failure = {('positive-engine-evidence-substitution', 6): 'RETAINED_ENGINE_EVIDENCE',
                   ('transitive-origin-substitution', 2): 'TRANSITIVE_DEPENDENCY_ORIGIN',
                   ('positive-mode-substitution', 3): 'RUN_MODE', ('wrong-command', 2): 'STAGE_COMMAND_PIN', ('component-pin', 2): 'COMPONENT_PIN',
                   ('wrong-strategy', 3): 'FACTORY_PIN_MISMATCH',
                   ('wrong-source-scope', 2): 'AUTHORITY_SCOPE',
                   ('tampered-output', 4): 'INPUT_PIN',
                   ('duplicate-census', 3): 'CYCLE3_CENSUS_DRIFT',
                   ('extra-census', 3): 'CYCLE3_CENSUS_DRIFT'}.get((drill, index))
        if failure:
            with pytest.raises(ValueError, match=failure):
                execute(stage, plan_path, seal(canonical(plan)))
            assert not (staging / 'completion.json').exists()
            failure_record = json.loads((staging / f'{index}.failure.json').read_bytes())
            assert failure_record['exception_type'] == 'ValueError'
            assert failure in failure_record['reason']
            if drill == 'wrong-strategy':
                assert json.loads((staging / '3.receipt.json').read_bytes())['status'] == 'REFUSED'
            return
        previous = execute(stage, plan_path, seal(canonical(plan)))
        outputs[str(index)] = seal((staging / f'{index}.output.json').read_bytes())

    manifest = json.loads((staging / '6.output.json').read_bytes())
    reconciliation = json.loads((staging / '5.output.json').read_bytes())
    if mode == 'POSITIVE_FIXTURE':
        adapter = json.loads((staging / '3.output.json').read_bytes())
        packet = adapter['factory_packet']
        assert adapter['offline_service']['payload']['unique_feature_computations'] > 0
        signals = packet['scanner_signal_batch']['payload']['signal_counts']
        assert signals['UNKNOWN'] < 2880
        accepted = json.loads((staging / '4.output.json').read_bytes())
        assert accepted['result']['factory_report_sha256']
        assert manifest['evidence']['offline_service_sha256'] == accepted['offline_service_sha256']
        assert reconciliation['status'] == 'PASS' and len(reconciliation['dispositions']) == 2880
        assert manifest['status'] == 'PASS' and manifest['results']['opportunities'] == 2880
        assert manifest['evidence']['factory_sha256'] == outputs['4']
    else:
        assert reconciliation['population_count'] == 0
        assert len(reconciliation['exclusions']) == 2880
        assert reconciliation['coverage_status'] == 'PARTIAL'
        assert manifest['status'] == 'UNAVAILABLE'
        assert manifest['limitations']['historical_known_at_ms_unset_share'] == 1
        assert manifest['evidence']['census_sha256'] == outputs['2']
        assert manifest['limitations']['decision_point_count'] == 2880
        assert manifest['data_conditions']['warmup'] == dict(
            window=[warmup, start], interval_count=(start - warmup) // 900_000,
            included_in_decision_population=False)
    assert not (staging / 'completion.json').exists()
    assert not (tmp_path / 'unused-owner-path').exists()

    from aql.research import btc_rehearsal_final_stage
    from aql.research.btc_rehearsal_receipts import publish_completion, publish_unavailable

    before = dict(schema='aql.rehearsal.warehouse-attestation.v1', integration_run_id='fixture',
                  source_identity='fixture', phase='BEFORE', inventory_sha256=seal(b'fixture'),
                  inventory_scope_sha256=seal(b'fixture-scope'))
    after = dict(before, phase='AFTER')
    final_command = seal(Path(btc_rehearsal_final_stage.__file__).read_bytes())
    command_pins = dict.fromkeys(STAGES[:-1], command_pin) | dict.fromkeys(STAGES[:2], preflight_pin)
    final_plan = dict(run_mode=mode, staging=str(staging), run_id='fixture', command_sha256=final_command,
                      command_pins=command_pins, previous_receipt_sha256=previous, source_identity='fixture',
                      environment_plan=environment_plan, component_pins=component_pins,
                      track_a_root=str(checkout), track_a_head=expected,
                      before=before, after=after, before_sha256=seal(canonical(before)),
                      after_sha256=seal(canonical(after)))
    plan_path.write_bytes(canonical(final_plan))
    if drill == 'dirty-postcheck':
        (repo / 'unexpected.txt').write_text('fixture')
        with pytest.raises(ValueError, match='ENVIRONMENT_IDENTITY'):
            btc_rehearsal_final_stage.execute(plan_path, seal(canonical(final_plan)))
        assert (staging / '7.failure.json').exists()
        assert not (staging / 'completion.json').exists()
        return
    terminal = btc_rehearsal_final_stage.execute(plan_path, seal(canonical(final_plan)))
    if drill == 'positive-tampered-after-final':
        database = staging / 'fixture-factory.sqlite'
        database.write_bytes(database.read_bytes() + b'substitution')
        with pytest.raises(ValueError, match='REHEARSAL_FIXTURE_FACTORY_DB'):
            publish_completion(staging, run_id='fixture', terminal_pin=terminal,
                               command_pins=command_pins | {STAGES[-1]: final_command}, run_mode=mode)
        assert not (staging / 'completion.json').exists()
        return
    publisher = publish_completion if mode == 'POSITIVE_FIXTURE' else publish_unavailable
    publisher(staging, run_id='fixture', terminal_pin=terminal,
              command_pins=command_pins | {STAGES[-1]: final_command}, run_mode=mode)
    if mode == 'POSITIVE_FIXTURE':
        assert json.loads((staging / '7.output.json').read_bytes())['status'] == 'PASS'
        completion = json.loads((staging / 'completion.json').read_bytes())
        assert completion['status'] == 'PASS' and completion['run_mode'] == mode
        assert not (staging / 'unavailable.json').exists()
    else:
        assert json.loads((staging / 'unavailable.json').read_bytes())['status'] == 'UNAVAILABLE'
        assert not (staging / 'completion.json').exists()
