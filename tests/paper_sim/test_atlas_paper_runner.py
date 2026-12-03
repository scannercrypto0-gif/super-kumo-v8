"""Offline coverage using generated candles and a verification-boundary fixture."""

from dataclasses import asdict
from io import BytesIO
import json
import socket
from zipfile import ZipFile

import pytest

from aql.observation.contracts import digest
from aql.observation.position_journal import DurablePositionJournal
from aql.paper_sim.contracts import Policy
from aql.warehouse.storage import seal
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from tests.test_warehouse import warehouse
from tools import atlas_paper_runner as runner
from tools.atlas_017_owner_one_shot import STRATEGY

START = 1680307200000
BAR_COUNT = 40
END = START + BAR_COUNT * runner.STEP


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail('paper runner attempted network access')

    monkeypatch.setattr(socket, 'socket', denied)
    monkeypatch.setattr(socket, 'getaddrinfo', denied)


def publish_fixture(target):
    name = 'BTCUSDT-1m-2023-04-01'
    key = f'data/spot/daily/klines/BTCUSDT/1m/{name}.zip'
    data = BytesIO()
    lines = []
    for index in range(BAR_COUNT * 15):
        opened = START + index * 60_000
        slot = index // 15
        change = slot if slot < 20 else 40 - slot
        price = f'{100 + change / 100:.2f}'
        lines.append(f'{opened},{price},{price},{price},{price},1,{opened + 59999},1,1,1,1,0\n')
    with ZipFile(data, 'w') as output:
        output.writestr(name + '.csv', ''.join(lines))
    raw = data.getvalue()
    checksum = f'{seal(raw)}  {name}.zip'.encode()
    with target.writer():
        target.import_archive(raw, checksum, key, observed_ms=START + runner.DAY)


def job_for(root):
    definition = StrategyDefinition(STRATEGY, registry=IndicatorRegistryV2()).to_dict()
    return dict(schema='aql.atlas.paper-runner-job.v1', warehouse_root=str(root),
                start_ms=START, end_ms=END, definition=definition, authorization='',
                authorization_sha256='', registration_sha256='', trust_sha256='',
                owner_trust_approval='', owner_trust_approval_sha256='', market_snapshots=None)


def test_dry_run_and_restart_after_journal_prefix(tmp_path, monkeypatch):
    source = warehouse(tmp_path / 'source')
    publish_fixture(source)
    output = tmp_path / 'journal'
    output.mkdir()
    job = job_for(source.root)
    registration = {'strategy_sha256': job['definition']['digest']}
    monkeypatch.setattr(runner, '_registered', lambda _: (registration, output, Policy()))

    first = runner.run(job, dry_run=True)
    assert first == runner.run(job, dry_run=True)
    assert first['orders'] == 0 and first['trading_authority'] == 'NONE'
    assert first['bar_count'] == BAR_COUNT
    assert list(output.iterdir()) == []
    assert len(first['events']) >= 2
    opening = first['events'][0]
    payload = json.loads(opening['reason'])
    assert opening['kind'] == 'opened'
    assert payload['market_state']['as_of_ms'] == opening['event_ms'] - 1
    assert {p['state'] for p in payload['market_state']['fields'].values()} == {'UNAVAILABLE'}

    path = output / 'btc-paper-position-events.jsonl'
    append = DurablePositionJournal.append

    def interrupted(self, event):
        result = append(self, event)
        raise RuntimeError('interrupted after durable append')

    with monkeypatch.context() as patch:
        patch.setattr(DurablePositionJournal, 'append', interrupted)
        with pytest.raises(RuntimeError, match='interrupted'):
            runner.run(job, dry_run=False)
    assert len(DurablePositionJournal(path).ledger.events) == 1
    assert first == runner.run(job, dry_run=False)
    original = path.read_bytes()
    assert first == runner.run(job, dry_run=False)
    assert path.read_bytes() == original
    assert first['events'] == [asdict(e) for e in DurablePositionJournal(path).ledger.events.values()]


def test_guard_refuses_holdout_before_registration_and_store(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    job['end_ms'] = runner.HOLDOUT_START_MS + runner.STEP
    monkeypatch.setattr(runner, '_registered', lambda _: pytest.fail('opened registration'))
    with pytest.raises(ValueError, match='HOLDOUT_OR_WINDOW_SCOPE'):
        runner.run(job, dry_run=False)
    assert not list(tmp_path.iterdir())


def test_wrong_approved_version_refuses_before_store_open(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    monkeypatch.setattr(runner, '_registered',
                        lambda _: ({'strategy_sha256': '0' * 64}, tmp_path, Policy()))
    with pytest.raises(ValueError, match='EXACT_STRATEGY_VERSION_REQUIRED'):
        runner.run(job, dry_run=True)


def test_registration_requires_existing_exact_receipt(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    authorization = {'policy': asdict(Policy())}
    computed = {'status': 'REGISTERED_QUALIFIED_PAPER'}
    monkeypatch.setattr(runner, 'verify_qualified_scope', lambda *a, **k: (computed, tmp_path))
    monkeypatch.setattr(runner, 'read', lambda *_: authorization)
    with pytest.raises(ValueError, match='QUALIFIED_REGISTRATION_MISMATCH'):
        runner.run(job, dry_run=True)


def test_market_snapshot_accepts_unknown_publication_but_rejects_future_points():
    snapshot = runner._unavailable(START)
    snapshot['fields']['gold'] = dict(state='AVAILABLE', value='100', source='fixture', reason=None,
                                      observation_ms=START, publication_ms=None,
                                      ingested_ms=START, available_at_ms=START)
    snapshot['snapshot_sha256'] = digest({k: v for k, v in snapshot.items() if k != 'snapshot_sha256'})
    assert runner._market_snapshots(snapshot) == [snapshot]
    snapshot['fields']['gold']['available_at_ms'] = START + 1
    snapshot['snapshot_sha256'] = digest({k: v for k, v in snapshot.items() if k != 'snapshot_sha256'})
    with pytest.raises(ValueError, match='SNAPSHOT_FUTURE_OR_INVALID_POINT'):
        runner._market_snapshots(snapshot)
