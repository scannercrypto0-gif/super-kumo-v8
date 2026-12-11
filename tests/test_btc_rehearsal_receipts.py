import json

import pytest

from aql.research.btc_rehearsal_evidence import STAGES
from aql.research.btc_rehearsal_receipts import publish_completion, publish_unavailable, retain_stage
from aql.research.btc_rehearsal_terminal import publish
from aql.warehouse.storage import canonical, seal


@pytest.mark.parametrize('unavailable', [False, True])
def test_terminal_chain_and_unavailable_never_publish_as_pass(tmp_path, unavailable):
    previous = None
    mode = 'DIAGNOSTIC' if unavailable else 'POSITIVE_FIXTURE'
    database = tmp_path / 'fixture-factory.sqlite'
    if not unavailable:
        database.write_bytes(b'mock retained database for publication unit test')
    commands = {stage: seal(stage.encode()) for stage in STAGES}
    for index, stage in enumerate(STAGES):
        status = 'UNAVAILABLE' if unavailable and index >= 3 else 'PASS'
        output = {'status': status}
        if not unavailable and index == 4:
            output['db_sha256'] = seal(database.read_bytes())
        previous = retain_stage(tmp_path, run_id='fixture', stage=stage, command=stage.encode(),
                                command_pin=commands[stage], previous_pin=previous,
                                output=output, log=status.encode(), status=status, run_mode=mode)
    args = dict(run_id='fixture', command_pins=commands, terminal_pin=previous, run_mode=mode)
    if unavailable:
        with pytest.raises(ValueError, match='REHEARSAL_RUN_MODE'):
            publish_completion(tmp_path, **args)
        assert (tmp_path / '7.log').read_bytes() == b'UNAVAILABLE'
        assert not (tmp_path / 'completion.json').exists()
        plan = dict(schema='aql.rehearsal.terminal-plan.v1', staging=str(tmp_path),
                    outcome='UNAVAILABLE', **args)
        path = tmp_path / 'terminal-plan.json'
        raw = canonical(plan)
        path.write_bytes(raw)
        with pytest.raises(ValueError, match='REHEARSAL_TERMINAL_PLAN_PIN'):
            publish(path, '0' * 64)
        for changes, error in (({'run_mode': 'POSITIVE_FIXTURE'}, 'RUN_MODE'),
                               ({'outcome': 'PASS'}, 'RUN_MODE'), ({'run_mode': None}, 'RUN_MODE')):
            altered = canonical(plan | changes)
            path.write_bytes(altered)
            with pytest.raises(ValueError, match=error):
                publish(path, seal(altered))
        missing = canonical({key: value for key, value in plan.items() if key != 'run_mode'})
        path.write_bytes(missing)
        with pytest.raises(ValueError, match='TERMINAL_PLAN'):
            publish(path, seal(missing))
        path.write_bytes(raw)
        publish(path, seal(raw))
        recorded = json.loads((tmp_path / 'unavailable.json').read_bytes())
        assert recorded['status'] == 'UNAVAILABLE'
        assert recorded['terminal_receipt_sha256'] == previous
    else:
        with pytest.raises(ValueError, match='REHEARSAL_RUN_MODE'):
            publish_unavailable(tmp_path, **args)
        assert len(publish_completion(tmp_path, **args)) == 64
        with pytest.raises(FileExistsError):
            publish_completion(tmp_path, **args)


def test_failed_predecessor_keeps_prior_artifacts_and_refuses_successor(tmp_path):
    stage, successor = STAGES[:2]
    command = stage.encode()
    pin = retain_stage(tmp_path, run_id='fixture', stage=stage, command=command,
                       command_pin=seal(command), previous_pin=None, output={'error': 'fixture'},
                       log=b'failure retained', status='REFUSED')
    with pytest.raises(ValueError, match='REHEARSAL_PREDECESSOR_REFUSED'):
        retain_stage(tmp_path, run_id='fixture', stage=successor, command=successor.encode(),
                     command_pin=seal(successor.encode()), previous_pin=pin, output={},
                     log=b'would fail', status='PASS')
    assert (tmp_path / '0.log').read_bytes() == b'failure retained'
    assert not list(tmp_path.glob('1.*'))
