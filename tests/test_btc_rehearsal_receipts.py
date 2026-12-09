import pytest

from aql.research.btc_rehearsal_evidence import STAGES
from aql.research.btc_rehearsal_receipts import publish_completion, retain_stage
from aql.warehouse.storage import seal


@pytest.mark.parametrize('unavailable', [False, True])
def test_terminal_chain_and_unavailable_never_publish_as_pass(tmp_path, unavailable):
    previous = None
    commands = {stage: seal(stage.encode()) for stage in STAGES}
    for index, stage in enumerate(STAGES):
        status = 'UNAVAILABLE' if unavailable and index >= 3 else 'PASS'
        previous = retain_stage(tmp_path, run_id='fixture', stage=stage, command=stage.encode(),
                                command_pin=commands[stage], previous_pin=previous,
                                output={'status': status}, log=status.encode(), status=status)
    args = dict(run_id='fixture', command_pins=commands, terminal_pin=previous)
    if unavailable:
        with pytest.raises(ValueError, match='REHEARSAL_COMPLETION_REFUSED'):
            publish_completion(tmp_path, **args)
        assert (tmp_path / '7.log').read_bytes() == b'UNAVAILABLE'
        assert not (tmp_path / 'completion.json').exists()
    else:
        assert len(publish_completion(tmp_path, **args)) == 64
        with pytest.raises(FileExistsError):
            publish_completion(tmp_path, **args)
