"""Offline coverage using generated candles and a verification-boundary fixture."""

from dataclasses import asdict
from datetime import date
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from zipfile import ZipFile

import pytest

from aql.observation.contracts import digest
from aql.observation.market_state import snapshot, source_url
from aql.observation.position_journal import DurablePositionJournal, JournalIntegrityError
from aql.paper_sim.contracts import Policy
from aql.warehouse.storage import seal
from research_wp_r0.frozen_research_plan import commit_research_plan
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from tests.test_warehouse import warehouse
from tools import atlas_paper_runner as runner
from tools.atlas_017_owner_one_shot import STRATEGY
from tools.atlas_paper_registration import register_qualified
from tools.pit_oos_readiness import proof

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


def fixture_run(job, *, dry_run):
    return runner._run(job, warehouse(job['warehouse_root']), dry_run=dry_run)


@pytest.fixture
def qualified_job(tmp_path):
    source = warehouse(tmp_path / 'source')
    publish_fixture(source)
    output = tmp_path / 'journal'
    inputs, custody, owner = (tmp_path / name for name in ('inputs', 'trust', 'owner'))
    for folder in (output, inputs, custody, owner):
        folder.mkdir()
    job = job_for(source.root)
    executable = proof.openssl_path()
    keys = {}
    for role in (*proof.ROLES, 'audit'):
        signer = owner / f'{role}.pem'
        subprocess.run([executable, 'genpkey', '-algorithm', 'ED25519', '-out', str(signer)], check=True)
        keys[role] = subprocess.check_output(
            [executable, 'pkey', '-in', str(signer), '-pubout']).decode().replace('\r\n', '\n')

    def sign(role, payload):
        message = owner / 'ephemeral-message.json'
        message.write_bytes(proof.canonical(dict(role=role, payload=payload)))
        signature = subprocess.check_output([executable, 'pkeyutl', '-sign', '-rawin',
                                             '-inkey', str(owner / f'{role}.pem'), '-in', str(message)])
        return dict(role=role, payload=payload, signature=base64.b64encode(signature).decode())

    step = runner.STEP
    embargo = 259_200_000
    times = dict(first_open_ms=step, train_end_ms=3 * step, validation_start_ms=3 * step + embargo,
                 validation_end_ms=5 * step + embargo, oos_start_ms=5 * step + 2 * embargo,
                 oos_end_ms=7 * step + 2 * embargo, step_ms=step)
    previous = dict(times, decision='APPROVED_RESEARCH_ONLY', authority='NONE', source_sha256='3' * 64,
                    rights_sha256='5' * 64, rights_use='PERSONAL_NONCOMMERCIAL_RESEARCH',
                    terms_version='fixture', terms_from_ms=0, terms_until_ms=times['oos_end_ms'] + step,
                    approval_ms=3000, custody_sha256='6' * 64, slot_limit=8, byte_limit=4096,
                    spend_ceiling=0)
    release = dict(source_sha256=previous['source_sha256'], rights_sha256=previous['rights_sha256'],
                   open_ms=step, close_ms=2 * step - 1, first_available_ms=2 * step,
                   version=1, correction_of=None, content_sha256='7' * 64)
    plan, plan_sha = commit_research_plan(
        'fixture-registered-ast', [('fixture', job['definition']['digest'])],
        protocol_digest='2' * 64, dataset_digest=previous['source_sha256'],
        split_digest=digest(times),
        metrics=['net'], selection_rule={'mode': 'fixed'}, cost_model={'mode': 'mock'},
        baseline_digest='4' * 64,
    )

    def write(path, document):
        raw = proof.canonical(document)
        path.write_bytes(raw)
        return seal(raw)

    plan_path = inputs / 'plan.json'
    plan_path.write_bytes(plan)
    first = release['first_available_ms']
    owner_proof = sign('owner', dict(previous, plan_sha256=plan_sha))
    release_proof = sign('publisher', release)
    receipt_proof = sign('receiver', dict(release_sha256=seal(proof.canonical(release_proof)),
                                         received_ms=first + 1))
    bundle = dict(owner=owner_proof, publisher=release_proof, receiver=receipt_proof,
                  witness=sign('witness', dict(owner_sha256=seal(proof.canonical(owner_proof)),
                                               plan_sha256=plan_sha, witnessed_ms=4000)),
                  custodian=sign('custodian', dict(received_sha256=seal(proof.canonical(receipt_proof)),
                      content_sha256=release['content_sha256'], custody_sha256=previous['custody_sha256'],
                      committed_ms=first + 2, immutable_ack=True, holdout='SEALED_UNOPENED')))
    bundle_path = inputs / 'bundle.json'
    bundle_sha = write(bundle_path, bundle)

    trust_path = custody / 'trust.json'
    trust_sha = write(trust_path, keys)
    trust_approval = owner / 'trust-approval.json'
    approval_sha = write(trust_approval, dict(schema='aql.paper.owner-trust-approval.v1',
                                               trust_sha256=trust_sha))
    factory = inputs / 'result.json'
    factory_sha = write(factory, dict(schema='aql.factory.prospective-result.v1',
                                      evidence_grade='REAL_PROSPECTIVE_PIT_OOS', plan_sha256=plan_sha,
                                      population_sha256='8' * 64, holdout='SEALED_UNOPENED', orders=0,
                                      trading_authority='NONE', strategy_sha256=job['definition']['digest'],
                                      factory_package_sha256='9' * 64))
    audit_payload = dict(decision='ACCEPTED_REAL_PROSPECTIVE_PIT_OOS', factory_result_sha256=factory_sha,
                         plan_sha256=plan_sha, bundle_sha256=bundle_sha, holdout='SEALED_UNOPENED',
                         strategy_sha256=job['definition']['digest'],
                         population_sha256='8' * 64, timing_sha256='a' * 64, custody_sha256='b' * 64,
                         independent_review_sha256='c' * 64, reviewed_ms=previous['oos_end_ms'])
    audit = sign('audit', audit_payload)
    policy = asdict(Policy())
    protected = [str(source.root)]
    scope = sign('owner', dict(decision='APPROVED_LOCAL_PAPER_REGISTRATION', trading_authority='NONE',
                               factory_result_sha256=factory_sha, audit_sha256=digest(audit),
                               policy_sha256=digest(policy), output_root=str(output),
                               protected_roots=protected, strategy_sha256=job['definition']['digest'],
                               approved_ms=previous['oos_end_ms'], expires_ms=4102444800000))
    authorization = inputs / 'authorization.json'
    authorization_sha = write(authorization, dict(
        schema='aql.pit-qualified-paper-request.v1', trust=str(trust_path), bundle=str(bundle_path),
        bundle_sha256=bundle_sha, plan=str(plan_path), plan_sha256=plan_sha, factory_result=str(factory),
        factory_result_sha256=factory_sha, audit=audit, owner=scope, output_root=str(output),
        protected_roots=protected, policy=policy,
    ))
    receipt = register_qualified(authorization, authorization_sha, trust_pin=trust_sha,
                                 trust_approval_path=trust_approval, trust_approval_pin=approval_sha)
    registration_file = output / f'{authorization_sha}.json'
    assert receipt['strategy_sha256'] == job['definition']['digest']
    job.update(authorization=str(authorization), authorization_sha256=authorization_sha,
               registration_sha256=seal(registration_file.read_bytes()), trust_sha256=trust_sha,
               owner_trust_approval=str(trust_approval), owner_trust_approval_sha256=approval_sha)
    return job, output


@pytest.mark.parametrize('phase', ['torn-stage', 'published'])
def test_signed_registration_and_restart_after_real_process_exit(qualified_job, phase):
    job, output = qualified_job
    registered_files = list(output.iterdir())
    first = fixture_run(job, dry_run=True)
    assert first == fixture_run(job, dry_run=True)
    assert first['orders'] == 0 and first['trading_authority'] == 'NONE'
    assert first['bar_count'] == BAR_COUNT
    assert list(output.iterdir()) == registered_files
    assert first['warehouse_inventory_before'] == first['warehouse_inventory_after']
    assert first['inventory_scope'] == runner.INVENTORY_SCOPE
    assert first['cost_assumptions']['half_spread_bps_per_side'] == Policy().half_spread_bps
    assert len(first['events']) >= 2
    opening = first['events'][0]
    payload = json.loads(opening['reason'])
    assert opening['kind'] == 'opened'
    assert payload['market_state']['as_of_ms'] == opening['event_ms'] - 1
    assert {p['state'] for p in payload['market_state']['fields'].values()} == {'UNAVAILABLE'}

    path = output / 'btc-paper-position-events.jsonl'
    repo = Path(__file__).resolve().parents[2]
    program = """
import json, os, sys
from tools import atlas_paper_runner as r
from aql.observation.position_journal import DurablePositionJournal
from tests.test_warehouse import warehouse
def interrupted(self, event):
    with self.path.open('ab') as stream:
        stream.write(b'{"torn":')
        stream.flush()
        os.fsync(stream.fileno())
    os._exit(73)
if sys.argv[2] == 'torn-stage':
    DurablePositionJournal._append_locked = interrupted
else:
    original = r.durable_replace
    def interrupted_after_publish(source, target):
        original(source, target)
        os._exit(73)
    r.durable_replace = interrupted_after_publish
job = json.loads(sys.argv[1])
r._run(job, warehouse(job['warehouse_root']), dry_run=False)
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', program, json.dumps(job), phase], cwd=repo,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (repo / 'src', repo)))),
        capture_output=True, timeout=60,
    )
    assert result.returncode == 73, result.stderr.decode()
    if phase == 'torn-stage':
        assert not path.exists()
        assert (output / 'btc-paper-position-events.pending.writer.lock').exists()
        assert (output / 'btc-paper-position-events.pending').read_bytes() == b'{"torn":'
    else:
        assert first['events'] == [asdict(e) for e in DurablePositionJournal(path).ledger.events.values()]
    assert first == fixture_run(job, dry_run=False)
    original = path.read_bytes()
    assert not (output / 'btc-paper-position-events.pending.writer.lock').exists()
    assert first == fixture_run(job, dry_run=False)
    assert path.read_bytes() == original
    assert first['events'] == [asdict(e) for e in DurablePositionJournal(path).ledger.events.values()]


def test_original_torn_journal_is_preserved(qualified_job):
    job, output = qualified_job
    path = output / 'btc-paper-position-events.jsonl'
    path.write_bytes(b'{"torn":')
    with pytest.raises(JournalIntegrityError, match='torn record'):
        fixture_run(job, dry_run=False)
    assert path.read_bytes() == b'{"torn":'


def test_guard_refuses_holdout_before_registration_and_store(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    job['end_ms'] = runner.HOLDOUT_START_MS + runner.STEP
    monkeypatch.setattr(runner, '_registered', lambda _: pytest.fail('opened registration'))
    with pytest.raises(ValueError, match='HOLDOUT_OR_WINDOW_SCOPE'):
        fixture_run(job, dry_run=False)
    assert not list(tmp_path.iterdir())


def test_wrong_approved_version_refuses_before_store_open(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    monkeypatch.setattr(runner, '_registered',
                        lambda _, **kw: ({'strategy_sha256': '0' * 64}, tmp_path, Policy()))
    with pytest.raises(ValueError, match='EXACT_STRATEGY_VERSION_REQUIRED'):
        fixture_run(job, dry_run=True)


def test_registration_requires_existing_exact_receipt(tmp_path, monkeypatch):
    job = job_for(tmp_path / 'absent')
    authorization = {'policy': asdict(Policy())}
    computed = {'status': 'REGISTERED_QUALIFIED_PAPER'}
    monkeypatch.setattr(runner, 'verify_qualified_scope', lambda *a, **k: (computed, tmp_path))
    monkeypatch.setattr(runner, 'read', lambda *_: authorization)
    with pytest.raises(ValueError, match='QUALIFIED_REGISTRATION_MISMATCH'):
        fixture_run(job, dry_run=True)


def test_market_snapshot_accepts_admitted_unknown_publication_and_rejects_future_points():
    point = dict(field='dollar_index', value='100', source=source_url('dollar_index', date(2023, 4, 1)),
                 observation_ms=START, publication_ms=None, ingested_ms=START, available_at_ms=START)
    document = snapshot([point], START)
    assert runner._market_snapshots(document) == [document]
    document['fields']['dollar_index']['available_at_ms'] = START + 1
    document['snapshot_sha256'] = digest({k: v for k, v in document.items() if k != 'snapshot_sha256'})
    with pytest.raises(ValueError, match='MARKET_SNAPSHOT_FUTURE'):
        runner._market_snapshots(document)


def test_market_snapshot_rejects_gold_from_unsupported_source():
    document = snapshot([], START)
    document['fields']['gold'] = dict(state='AVAILABLE', value='100', source='fixture', reason=None,
                                     observation_ms=START, publication_ms=None,
                                     ingested_ms=START, available_at_ms=START)
    document['snapshot_sha256'] = digest({k: v for k, v in document.items() if k != 'snapshot_sha256'})
    with pytest.raises(ValueError, match='MARKET_POINT_SOURCE_NOT_ADMITTED'):
        runner._market_snapshots(document)


def test_inventory_compares_unselected_pre_holdout_shard_without_opening_later(tmp_path, monkeypatch):
    target = warehouse(tmp_path / 'source')
    publish_fixture(target)
    extra = target.path('bars/2023-04-02.sqlite')
    later = target.path('bars/2026-11-23.sqlite')
    extra.write_bytes(b'original')
    later.write_bytes(b'untouched')
    open_file = Path.open

    def checked(path, *args, **kwargs):
        assert path != later, 'post-Holdout shard payload opened'
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', checked)
    before = runner.scoped_inventory(target)
    extra.write_bytes(b'replaced')
    assert runner.scoped_inventory(target) != before


@pytest.mark.parametrize('drive', ['C', 'D'])
def test_cli_owner_path_rejects_other_drives_before_read(monkeypatch, drive):
    # Keep the irreversible CLI socket hook out of the parent pytest process.
    monkeypatch.setattr(sys, 'addaudithook', lambda _: None)
    monkeypatch.setattr(sys, 'argv', ['paper', '--job', f'{drive}:/ATLAS/Paper/job.json',
                                      '--job-sha256', '0' * 64, '--dry-run'])
    monkeypatch.setattr(runner, 'read', lambda *_: pytest.fail('opened owner job on a foreign drive'))
    with pytest.raises(ValueError, match='RESEARCH_OWNER_PATH_REQUIRES_E_DRIVE'):
        runner.main()


@pytest.mark.parametrize(
    ('candidate', 'error'),
    [('E:/ATLAS/OtherWarehouse', 'PRODUCTION_WAREHOUSE_REQUIRED'),
     ('E:/ATLAS/other/../DataWarehouse', 'RESEARCH_OWNER_PATH_ALIAS'),
     ('E:/ATLAS/DataWarehouse.', 'RESEARCH_OWNER_PATH_ALIAS'),
     ('E:/ATLAS/DATAWA~1', 'RESEARCH_OWNER_PATH_ALIAS')],
)
def test_owner_warehouse_alias_or_override_refused_before_open(monkeypatch, candidate, error):
    monkeypatch.setattr(runner, 'HistoricalWarehouse', lambda *_: pytest.fail('opened warehouse'))
    with pytest.raises(ValueError, match=error):
        runner._production_warehouse(candidate)


def test_resolved_journal_destination_cannot_overlap_or_change(tmp_path, monkeypatch):
    source = tmp_path / 'warehouse'
    nested = source / 'journal'
    nested.mkdir(parents=True)
    approved = tmp_path / 'approved'
    approved.mkdir()
    monkeypatch.setattr(runner, 'owner_path', lambda path: path.resolve(strict=True))
    with pytest.raises(ValueError, match='JOURNAL_WAREHOUSE_OVERLAP'):
        runner._resolved_output(nested, source, approved_output=nested)
    with pytest.raises(ValueError, match='JOURNAL_OUTPUT_SCOPE_CHANGED'):
        runner._resolved_output(nested, source, approved_output=approved)


def test_forward_fixture_crosses_signed_registration_strategy_and_lab(qualified_job):
    from aql.observation.paper_lifecycle import Observation, synthetic_lab_readback
    from tools.atlas_holdout import HOLDOUT_START_MS
    from tools.forward_paper_fixture import apply_fixture

    job, output = qualified_job
    bars = runner._warehouse_bars(warehouse(job['warehouse_root']), START, END)
    candidates = runner._eval_strategy(
        StrategyDefinition(job['definition']['definition'], registry=IndicatorRegistryV2()), bars)
    entry = next(stamp for stamp, state in candidates if state == 'ENTRY_SIGNAL')
    exit_ms = next(stamp for stamp, state in candidates if stamp > entry and state == 'EXIT_SIGNAL')
    journal = output / 'forward-synthetic-events.jsonl'

    def present(obs, presented_job=job, evidence='SYNTHETIC_TEST', source=None):
        return apply_fixture(presented_job, start_ms=START, evidence_class=evidence, observation=obs,
                             read_bars=source or (lambda: [row for row in bars if row['bar_close_ms'] <= obs.closed_ms]),
                             holding_ms=10, max_age_ms=2)

    denied_read = lambda: pytest.fail('payload opened before admission')
    with pytest.raises(ValueError, match='ADMISSION'):
        present(Observation('holdout', 'BTCUSDT', HOLDOUT_START_MS, HOLDOUT_START_MS, '99', True, True),
                source=denied_read)
    with pytest.raises(ValueError, match='ADMISSION'):
        present(Observation('historical', 'BTCUSDT', entry, entry, '99', True, True),
                evidence='BACKTEST', source=denied_read)
    with pytest.raises((ValueError, OSError)):
        present(Observation('unsigned', 'BTCUSDT', entry, entry, '99', True, True),
                presented_job=dict(job, registration_sha256=''), source=denied_read)
    assert not journal.exists()

    assert present(Observation('entry', 'BTCUSDT', entry, entry, '100', True, True)) == 'OPEN_MONITORED'
    assert present(Observation('outage', 'BTCUSDT', entry + 5, entry + 5, None, False, True),
                   source=denied_read) == 'OPEN_DATA_INTERRUPTED'
    assert present(Observation('due', 'BTCUSDT', entry + 10, entry + 10, None, False, True),
                   source=denied_read) == 'EXIT_PENDING'
    close = Observation('exit', 'BTCUSDT', exit_ms, exit_ms, '999', False, True)
    assert present(close) == 'CLOSED_VERIFIED'
    before = journal.read_bytes()
    assert present(close) == 'CLOSED_VERIFIED'
    assert journal.read_bytes() == before
    report = synthetic_lab_readback(DurablePositionJournal(journal))
    assert report['evidence_class'] == 'SYNTHETIC_TEST'
    assert [row['exit_price'] for row in report['positions']] == [str(next(row['close'] for row in bars if row['bar_close_ms'] == exit_ms))]
    assert report['positions'][0]['entry_price'] == str(next(row['close'] for row in bars if row['bar_close_ms'] == entry))


def test_synthetic_first_close_custody_to_admission_and_paper(tmp_path, monkeypatch, qualified_job):
    from hashlib import sha256
    import sqlite3

    from tools import forward_paper_admission as lane
    from tools.realtime_market_feed import service
    from tools.realtime_market_feed.close_snapshot import publish_close_snapshot

    job, _ = qualified_job
    root = tmp_path / 'separate-forward-root'
    dataset = 'ATLAS-FORWARD-SYNTHETIC-EXPERIMENT'
    custody = root / dataset / 'custody'
    custody.mkdir(parents=True)
    journals = root / dataset / 'journal'
    journals.mkdir()
    producer = service.PRODUCER_CODE_SHA256
    upstream = service.Store(tmp_path / 'upstream.sqlite')
    upstream.begin_run(['btcusdt'], 86400)
    collector = service.LiveService(['BTCUSDT'], upstream, websocket_only=True)
    try:
        for index in range(150):
            opened = START + index * 60000
            end = opened + 60000
            monkeypatch.setattr(service, 'utc_ms', lambda end=end: end + 5)
            price = str(100 + index // 15)
            message = {'e': 'kline', 's': 'BTCUSDT', 'k': {
                'i': '1m', 't': opened, 'T': end-1, 'x': True, 'o': price,
                'h': price, 'l': price, 'c': price, 'v': '1', 'n': 1}}
            collector._on_message(json.dumps({'stream': 'btcusdt@kline_1m', 'data': message}))
    finally:
        upstream.db.close()

    from aql.observation.directional_regime import Definition
    classifier = dict(period=60, threshold_bps=50)
    classifier_pin = Definition(**classifier).pin
    from research_wp_r0.strategy_dna_v2 import StrategyDNAV2
    from research_wp_r0.strategy_dna_v2_example import example
    from research_wp_r0.strategy_profile import profile_pin

    definition = StrategyDefinition(job['definition']['definition'], registry=IndicatorRegistryV2())
    dna = StrategyDNAV2(dict(example()[1].spec, v1_digest=definition.digest), v1_definition=definition)
    profile = dict(schema='aql.strategy-profile.v2', definition_sha256=definition.digest,
                   dna_sha256=dna.digest, category='SWING', primary=['trend'], preferred=['strength'],
                   market_regimes=['R1'], coin_regimes=['R1'], holding_ms=lane.STEP,
                   exit_recovery='FIRST_ELIGIBLE_OBSERVATION')
    profile_sha = profile_pin(definition, dna, profile)
    evaluation_sha = json.loads(Path(job['authorization']).read_bytes())['factory_result_sha256']
    grant = dict(dataset_id=dataset, mode=lane.ACTIVATE, evidence_class='SYNTHETIC_TEST',
                 issued_ms=START-1, start_ms=START, expires_ms=END,
                 producer_sha256=producer, registration_sha256=job['registration_sha256'],
                 strategy_sha256=job['definition']['digest'], holding_ms=lane.STEP, max_age_ms=3000, profile_sha256=profile_sha, classifier_sha256=classifier_pin, classifier_parameters=classifier,
                 evaluation_sha256=evaluation_sha, profile=profile, dna=dna.spec,
                 exit_policy='STRATEGY_OR_HOLDING', exit_recovery=profile['exit_recovery'],
                 execution='SYNTHETIC_CLOSE_SLIPPAGE_UNATTESTED', fee_bps=0)

    def sealed_close(count, offered):
        end = START + count * lane.STEP
        target = custody / f'{end}.sqlite'
        snap = publish_close_snapshot(upstream.path, target, symbol='BTCUSDT',
                                      start_ms=START, close_ms=end, cutoff_ms=end+10,
                                      producer_code_sha256=producer)
        clock = dict(schema='atlas.realtime-market-feed.validated-clock.v1',
                     method='WALL_MONOTONIC_BRACKET_V1', observed_at_ms=end+10, uncertainty_ms=1)
        with sqlite3.connect(target) as db:
            received = db.execute('SELECT received_ms FROM final_bar ORDER BY open_ms DESC LIMIT 1').fetchone()[0]
            effective = db.execute('SELECT MAX(commit_return_observed_at_ms) FROM final_bar_commit_witness').fetchone()[0]
        observed = dict(dataset_id=dataset, evidence_class='SYNTHETIC_TEST', mode=lane.ACTIVATE,
                        source_snapshot_sha256=snap['sha256'], event_ms=end-1, received_ms=received,
                        effective_available_ms=effective, orders=0, trading_authority='NONE')
        from tools.scanner_strategy_f.test_g1_g2_explicit_opportunity import OpportunityBridgeTests
        bridge = OpportunityBridgeTests()
        bridge.setUp()
        try:
            price = float(99 + count)
            bridge.now = end
            bridge.bar = type(bridge.bar)(symbol='BTCUSDT', interval='1m',
                                          bar_open=end-60000, bar_close=end-1, open=price, high=price,
                                          low=price, close=price, volume=1.0, is_final=True,
                                          source='binance_ws', ingested_at=end+1000,
                                          state=type(bridge.bar.state).RECEIVED).with_checksum()
            bridge.commit()
            native = bridge.emit(decision=bridge.decision(decision_cutoff_ms=end+2010,
                                 strategy_definition_sha256=grant['strategy_sha256'],
                                 decision_state='ENTRY_SIGNAL'),
                                 decision_ms=end+2010) if offered else None
        finally:
            bridge.doCleanups()
        scanner = dict(schema='aql.forward-synthetic-scanner-receipt.v1',
                       observation_sha256=digest(observed), strategy_sha256=grant['strategy_sha256'],
                       decision_ms=end+2010, outcome='OFFERED' if offered else 'FILTERED', native_receipt=native)
        return dict(dataset_id=dataset, grant_sha256=digest(grant), start_ms=START,
                    end_ms=end, decision_ms=end+2010, clock=dict(clock, observed_at_ms=end+2010), source_class=lane.WS,
                    feed_sha256=snap['sha256'], feed_database=str(target), scanner_receipt=scanner, scanner_receipt_sha256=digest(scanner))

    first = sealed_close(8, True)
    last = sealed_close(10, False)

    def run(scope=grant, evidence=first, registration=job):
        evidence = dict(evidence, grant_sha256=digest(scope))
        return lane._run(root, scope, digest(scope), evidence, digest(evidence), job=registration)

    with pytest.raises(ValueError, match='FORWARD_EXTERNAL_PIN'):
        lane._run(root, grant, '0' * 64, first, digest(first), job=job)
    for changes, error in [
        ({'feed_database': str(tmp_path / 'protected-historical.sqlite')}, 'STORAGE_NAMESPACE'),
        ({'start_ms': START-lane.STEP}, 'PROSPECTIVE_WINDOW'),
        ({'decision_ms': lane.HOLDOUT_START_MS}, 'PROSPECTIVE_WINDOW'),
        ({'clock': dict(first['clock'], uncertainty_ms=3000)}, 'CLOCK_EVIDENCE'),
        ({'source_class': 'BINANCE_SPOT_PUBLIC_REST_MARKET_DATA'}, 'SOURCE_SCOPE'),
    ]:
        with pytest.raises(ValueError, match=error):
            run(evidence=dict(first, **changes))
    with pytest.raises(ValueError, match='PROSPECTIVE_WINDOW'):
        run(scope=dict(grant, issued_ms=START+1))
    with pytest.raises(ValueError, match='EVIDENCE_SCOPE'):
        run(scope=dict(grant, evidence_class='LIVE_PAPER'))
    with pytest.raises(ValueError, match='ACTIVATION_GRANT'):
        run(registration=None)
    with pytest.raises(ValueError, match='STRATEGY_SCOPE'):
        run(scope=dict(grant, strategy_sha256='0'*64))
    with pytest.raises(ValueError, match='OBSERVATION_CANNOT_ACTIVATE'):
        run(scope=dict(grant, mode=lane.OBSERVE))
    bad = [
        (dict(profile=dict(profile, category='SCALPING')), 'FORWARD_PROFILE_PIN'),
        (dict(dna=dict(dna.spec, strategy_version='different')), 'PROFILE_DNA_DEFINITION_MISMATCH|PROFILE_SCOPE'),
        (dict(holding_ms=2 * lane.STEP), 'FORWARD_PROFILE_POLICY'),
        (dict(exit_recovery='UNSPECIFIED'), 'FORWARD_PROFILE_POLICY'),
        (dict(exit_policy='IMMEDIATE'), 'FORWARD_ACTIVATION_POLICY'),
        (dict(evaluation_sha256='0'*64), 'FORWARD_EVALUATION_PIN'),
    ]
    for changes, error in bad:
        with pytest.raises(ValueError, match=error):
            run(scope=dict(grant, **changes))
    evaluation_path = Path(json.loads(Path(job['authorization']).read_bytes())['factory_result'])
    original = evaluation_path.read_bytes()
    try:
        evaluation_path.write_bytes(original + b' ')
        with pytest.raises(ValueError, match='PIN'):
            run()
    finally:
        evaluation_path.write_bytes(original)
    observed = run(scope=dict(grant, mode=lane.OBSERVE), registration=None)
    assert observed['received_ms'] <= observed['effective_available_ms']
    assert not list(journals.iterdir())

    # A relabelled receipt with a valid outer file pin still fails native lineage.
    path = Path(first['feed_database'])
    original = path.read_bytes()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE final_bar_lineage SET receipt_json='{}'")
    with pytest.raises(ValueError, match='FEED_'):
        run(evidence=dict(first, feed_sha256=sha256(path.read_bytes()).hexdigest()))
    path.write_bytes(original)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE final_bar_commit_witness SET commit_return_observed_at_ms=?",
                   (first['decision_ms'] + 1,))
    with pytest.raises(ValueError, match='FEED_'):
        run(evidence=dict(first, feed_sha256=sha256(path.read_bytes()).hexdigest()))
    path.write_bytes(original)
    alias = tmp_path / 'protected-alias.sqlite'
    os.link(path, alias)
    with pytest.raises(ValueError, match='LINK_DENIED|SNAPSHOT_SCOPE'):
        run()
    alias.unlink()
    assert not list(journals.iterdir())

    with pytest.raises(ValueError, match='SCANNER_RECEIPT'):
        run(evidence=dict(first, scanner_receipt_sha256='0'*64))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE unrelated_historical (value TEXT)')
    with pytest.raises(ValueError, match='PARTITION_SCHEMA'):
        run(evidence=dict(first, feed_sha256=sha256(path.read_bytes()).hexdigest()))
    path.write_bytes(original)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO final_bar_lineage SELECT symbol,'5m',open_ms,receipt_json,receipt_sha256 "
                   "FROM final_bar_lineage LIMIT 1")
    with pytest.raises(ValueError, match='PARTITION_ROWS'):
        run(evidence=dict(first, feed_sha256=sha256(path.read_bytes()).hexdigest()))
    path.write_bytes(original)

    assert run()['status'] == 'OPEN_MONITORED'
    interrupted_end = first['end_ms'] + lane.STEP
    interrupted = dict(first, end_ms=interrupted_end, decision_ms=interrupted_end+10,
                       interruption='CLOCK_INVALID', clock={})
    for key in ('feed_database', 'feed_sha256', 'scanner_receipt', 'scanner_receipt_sha256'):
        del interrupted[key]
    pending = run(evidence=interrupted)
    assert pending['status'] == 'EXIT_PENDING'
    assert pending['lab']['positions'][0]['exit_price'] is None
    outcome = run(evidence=last)
    assert outcome['status'] == 'CLOSED_VERIFIED'
    assert outcome['lab']['positions'][0]['exit_price'] == '109'
    assert outcome['lab']['positions'][0]['entry_price'] == '107'
    assert outcome['orders'] == 0 and outcome['trading_authority'] == 'NONE'
    assert run(evidence=last) == outcome


    from aql.observation.strategy_regime_results import _pin, journal_pin, report as edge_report
    journal = DurablePositionJournal(journals / f'{digest(grant)}.jsonl')
    run_scope = dict(months=['2023-04'], minimum=2, strategy_sha256=grant['strategy_sha256'], profile_sha256=profile_sha,
                     classifier_sha256=classifier_pin, evaluation_sha256=evaluation_sha,
                     journal_sha256=journal_pin(journal), evidence_class='SYNTHETIC_TEST',
                     fee_bps=0, execution_price_basis='JOURNALED_PRICE_SLIPPAGE_UNATTESTED')
    edge = edge_report(journal, strategy_sha256=grant['strategy_sha256'], months=['2023-04'],
                       evidence_class='SYNTHETIC_TEST', fee_bps=0, minimum=2,
                       run=run_scope, expected_run_sha256=_pin(run_scope))
    assert edge['rows'][0]['coin_regime'] == 'R1'
    assert edge['rows'][0]['closed_trades'] == 1
    entry = next(iter(journal.ledger.events.values()))
    retained = journals / (json.loads(entry.reason)['regime_evidence_sha256'] + '.regime.json')
    retained.unlink()
    unknown = edge_report(journal, strategy_sha256=grant['strategy_sha256'], months=['2023-04'],
                          evidence_class='SYNTHETIC_TEST', fee_bps=0, minimum=2,
                          run=run_scope, expected_run_sha256=_pin(run_scope))
    assert unknown['rows'][-1]['closed_trades'] == 1
    assert unknown['run_sha256'] == edge['run_sha256']
    assert unknown['input_journal_sha256'] == edge['input_journal_sha256']
    assert edge['regime_evidence_census'][0]['verification'] == 'VERIFIED'
    assert unknown['regime_evidence_census'][0]['verification'] == 'UNAVAILABLE'
    assert edge['regime_evidence_census_sha256'] != unknown['regime_evidence_census_sha256']
    assert edge['effective_inputs_sha256'] != unknown['effective_inputs_sha256']
    assert edge['slippage_basis'] == 'UNATTESTED'
