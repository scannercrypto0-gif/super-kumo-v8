"""Synthetic native archive census. No source access."""
from io import BytesIO
from zipfile import ZipFile

import pytest

from aql.warehouse.engine import _parse_archive, parse_archive
from aql.warehouse.source import archive_window
from aql.warehouse.storage import seal

SYMBOL = 'ETHUSDT'
KEY = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2018-02.zip'
START, END = archive_window(KEY, symbol=SYMBOL)
MINUTE = 60_000


def archive(observations, *, key=KEY):
    name = key.rsplit('/', 1)[1]
    output = BytesIO()
    with ZipFile(output, 'w') as source:
        source.writestr(name[:-4] + '.csv', ''.join(
            f'{opened},1,{high},1,1,3,{closed},4,1,2,3,0\n'
            for opened, closed, high in observations
        ))
    raw = output.getvalue()
    return raw, f'{seal(raw)}  {name}\n'.encode()


def test_native_census_retains_only_valid_rows_and_counts_combined_defects():
    observations = [
        (START, START + 1, 2),
        (START + MINUTE + 1, START + 2 * MINUTE, 2),
        (START + 2 * MINUTE + 1, START + 3 * MINUTE, 2),
        (START + 3 * MINUTE + 1, START + 3 * MINUTE + 2, 2),
        (START + 4 * MINUTE, START + 4 * MINUTE + 1, 2),
        (START + 5 * MINUTE, START + 6 * MINUTE - 1, 2),
    ]
    raw, checksum = archive(observations)
    with pytest.raises(ValueError, match='NATIVE_TIME_OR_MARKET_FIELDS'):
        parse_archive(raw, checksum, KEY, END, symbol=SYMBOL)
    rows, _, failures = _parse_archive(
        raw, checksum, KEY, END, symbol=SYMBOL, census_time_defects=True,
    )
    assert failures == [
        (START, 'close'),
        (START + MINUTE + 1, 'offgrid'),
        (START + 2 * MINUTE + 1, 'offgrid'),
        (START + 3 * MINUTE + 1, 'close|offgrid'),
        (START + 4 * MINUTE, 'close'),
    ]
    assert [row['open_ms'] for row in rows] == [START + 5 * MINUTE]


@pytest.mark.parametrize(('observations', 'error'), [
    ([(START, START + 1, 0.5)], 'OHLC_INVALID'),
    ([(START, START + 1, 2), (START, START + 2, 2)], 'NATIVE_DUPLICATE_OR_ORDER'),
    ([(END, END + 1, 2)], 'NATIVE_TIME_OR_MARKET_FIELDS'),
])
def test_native_census_still_refuses_integrity_defects(observations, error):
    raw, checksum = archive(observations)
    with pytest.raises(ValueError, match=error):
        _parse_archive(raw, checksum, KEY, END, symbol=SYMBOL, census_time_defects=True)


def test_disposition_plans_legacy_and_parked_rows_without_writing(tmp_path):
    from aql.warehouse.engine import HistoricalWarehouse
    from aql.warehouse.native_anomaly import plan_admission

    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    raw, check = archive([(START, START + MINUTE - 1, 2)])
    with store.writer():
        store.import_archive(raw, check, KEY, observed_ms=END)

    raw, check = archive([(START, START + 1, 2),
                          (START + MINUTE, START + 2 * MINUTE - 1, 2)])
    rows, _, failures = _parse_archive(raw, check, KEY, END, symbol=SYMBOL,
                                      census_time_defects=True)
    shard = store.path(store._shard_name(START))
    before = shard.read_bytes(), shard.stat().st_ino, shard.stat().st_mtime_ns
    eligible, incidents = plan_admission(store, anomaly_id=seal(raw), key=KEY,
                                        valid_rows=rows, excluded_opens=[x[0] for x in failures])
    assert eligible == []
    assert [record['status'] for record in incidents] == [
        'LEGACY_ROW_CONFLICT', 'ADMIT_BLOCKED_LEGACY_SHARD',
    ]
    assert incidents[0]['open_ms'] == START
    assert incidents[1]['unadmitted_opens'] == [START + MINUTE]
    assert (shard.read_bytes(), shard.stat().st_ino, shard.stat().st_mtime_ns) == before


def one_bad_archive():
    return archive([
        (START + i * MINUTE, START + (i+1) * MINUTE - (2 if i == 0 else 1), 2)
        for i in range(100)
    ])


def pin_fixture(monkeypatch, raw, checksum):
    from aql.warehouse import native_anomaly

    rows, metadata, failed = _parse_archive(raw, checksum, KEY, END, symbol=SYMBOL,
                                            census_time_defects=True)
    pin = dict(key=KEY, zip_sha256=seal(raw), checksum_object_sha256=seal(checksum),
               csv_sha256=metadata['member_sha256'], rows=len(rows)+len(failed), failed_rows=1,
               close_failures=1, offgrid_failures=0, first_fail=START, last_fail=START,
               failing_list_sha256=seal(f'{START},close\n'.encode()), disposition='ROW_EXCLUDED')
    monkeypatch.setattr(native_anomaly, 'catalog', lambda: {KEY: pin})
    return native_anomaly


@pytest.mark.parametrize('interrupted_stage', [
    'detected', 'registered', 'disposition_committed', 'ingestion_complete',
])
def test_resume_native_anomaly_after_each_durable_stage(tmp_path, monkeypatch, interrupted_stage):
    from aql.warehouse.engine import HistoricalWarehouse

    raw, checksum = one_bad_archive()
    policy = pin_fixture(monkeypatch, raw, checksum)
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    advance = policy.advance

    def interrupt(warehouse, key, stage, payload):
        advance(warehouse, key, stage, payload)
        if stage == interrupted_stage:
            raise InterruptedError(stage)

    with store.writer():
        monkeypatch.setattr(policy, 'advance', interrupt)
        with pytest.raises(InterruptedError, match=interrupted_stage):
            policy.process(store, raw, checksum, KEY, END)

    monkeypatch.setattr(policy, 'advance', advance)
    with store.writer():
        retained_raw, retained_check, observed = policy.retained(store, KEY)
        result = policy.process(store, retained_raw, retained_check, KEY, observed)
        assert result['disposition'] == 'ROW_EXCLUDED'
        shard = store.path(store._shard_name(START))
        before = shard.read_bytes(), shard.stat().st_mtime_ns, shard.stat().st_ino
        policy.process(store, raw, checksum, KEY, END)
        assert (shard.read_bytes(), shard.stat().st_mtime_ns, shard.stat().st_ino) == before
        assert store.report()['one_minute_rows'] == 99
    assert len(policy.records(store)) == 1


@pytest.mark.parametrize(('kind', 'error'), [
    ('wrong_host', 'NATIVE_ANOMALY_SOURCE_URL'),
    ('wrong_checksum', 'PUBLISHER_CHECKSUM_MISMATCH'),
    ('corrupt_zip', 'ZIP_CORRUPT'),
    ('too_large', 'ARCHIVE_BOUND_OR_KEY'),
    ('wrong_symbol', 'ARCHIVE_KEY_INVALID'),
    ('wrong_period', 'NATIVE_ANOMALY_HOLDOUT'),
    ('catalog_mismatch', 'NATIVE_ANOMALY_CATALOG_MISMATCH'),
])
def test_inspection_stop_cases(monkeypatch, kind, error):
    from aql.warehouse import engine
    from aql.warehouse.source import HOST

    raw, checksum = one_bad_archive()
    policy = pin_fixture(monkeypatch, raw, checksum)
    key, symbol, url = KEY, SYMBOL, HOST + KEY
    if kind == 'wrong_host':
        url = 'https://example.invalid/' + key
    elif kind == 'wrong_checksum':
        checksum = b''
    elif kind == 'corrupt_zip':
        raw = b'bad zip'
        checksum = f'{seal(raw)}  {KEY.rsplit("/", 1)[1]}\n'.encode()
    elif kind == 'too_large':
        monkeypatch.setattr(engine, 'MAX_ZIP', len(raw)-1)
    elif kind == 'wrong_symbol':
        symbol = 'BTCUSDT'
    elif kind == 'wrong_period':
        monkeypatch.setattr(policy, 'HOLDOUT_START_MS', END-1)
    elif kind == 'catalog_mismatch':
        entries = policy.catalog()
        entries[KEY]['failing_list_sha256'] = seal(b'synthetic different census')
        monkeypatch.setattr(policy, 'catalog', lambda: entries)
    with pytest.raises(ValueError, match=error):
        policy.inspect(raw, checksum, key, symbol=symbol, source_url=url, observed_ms=END)


@pytest.mark.parametrize('catalogued', [True, False])
def test_whole_file_excluded_and_no_rows_ingested(tmp_path, monkeypatch, catalogued):
    from aql.warehouse.engine import HistoricalWarehouse

    raw, checksum = archive([(START, START + MINUTE - 2, 2),
                             (START + MINUTE, START + 2 * MINUTE - 1, 2)])
    policy = pin_fixture(monkeypatch, raw, checksum)
    pins = policy.catalog()
    pins[KEY]['disposition'] = 'FILE_EXCLUDED'
    monkeypatch.setattr(policy, 'catalog', lambda: pins if catalogued else {})
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    with store.writer():
        result = policy.process(store, raw, checksum, KEY, END)
        assert result['disposition'] == ('FILE_EXCLUDED' if catalogued else 'NEW_ANOMALY')
        assert not list(store.path('bars').glob('*.sqlite'))
        assert store.path(f'raw/{seal(raw)}.zip').read_bytes() == raw
        with pytest.raises(ValueError, match='NATIVE_ANOMALY_UNAUTHORIZED_INGESTION'):
            store._import_archive(raw, checksum, KEY, observed_ms=END,
                                  native_anomaly_id=result['anomaly_id'])


def synthetic_vision(data, monkeypatch):
    import socket

    from aql.warehouse.source import VisionHTTP

    class SyntheticVision(VisionHTTP):
        def discover(self, *, now_ms):
            return [dict(key=key, start_ms=archive_window(key, symbol=SYMBOL)[0],
                         end_ms=archive_window(key, symbol=SYMBOL)[1], size=len(values[0]))
                    for key, values in data.items()]

        def acquire(self, warehouse, key, **kwargs):
            payload, check = data[key]
            return warehouse.write_once(f'raw/{seal(payload)}.zip', payload), check

    def forbidden(*args, **kwargs):
        raise AssertionError('network disabled')

    monkeypatch.setattr(socket, 'socket', forbidden)
    return SyntheticVision(authority=dict(bulk_download_ref='synthetic',
                             source_rights_ref='synthetic', network_permission_ref='synthetic'),
                             symbol=SYMBOL, opener=forbidden)


@pytest.mark.parametrize('resilient', [False, True])
def test_runner_preserves_shard_parks_rows_and_continues(tmp_path, monkeypatch, resilient):
    from aql.warehouse import gap_registry
    from aql.warehouse.engine import HistoricalWarehouse
    from aql.warehouse.runner import run

    raw, checksum = one_bad_archive()
    pin_fixture(monkeypatch, raw, checksum)
    second_key = KEY.replace('2018-02', '2018-03')
    second_start, second_end = archive_window(second_key, symbol=SYMBOL)
    original, original_checksum = archive([(START, START + MINUTE - 1, 2)])
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    with store.writer():
        store.import_archive(original, original_checksum, KEY, observed_ms=END)
    name = second_key.rsplit('/', 1)[1]
    output = BytesIO()
    with ZipFile(output, 'w') as second_zip:
        second_zip.writestr(name[:-4] + '.csv',
            f'{second_start},1,2,1,1,3,{second_start+MINUTE-1},4,1,2,3,0\n')
    second_raw = output.getvalue()
    second_check = f'{seal(second_raw)}  {name}\n'.encode()
    data = {KEY: (raw, checksum), second_key: (second_raw, second_check)}

    source = synthetic_vision(data, monkeypatch)
    shard = store.path(store._shard_name(START))
    before = shard.read_bytes(), shard.stat().st_mtime_ns, shard.stat().st_ino
    result = run(store, source, now_ms=second_end, continue_on_source_error=resilient,
                 document_gaps=not resilient, admission_check=None if resilient else lambda _: None)
    assert result['status'] == 'DOCUMENTED_ANOMALIES_RESEARCH_BLOCKED'
    assert result['one_minute_rows'] == 2
    assert not result['failures']
    assert result['internal_gaps'][0][0] == START + 100 * MINUTE
    assert result['physical_gaps'][0][0] == START + MINUTE
    assert (shard.read_bytes(), shard.stat().st_mtime_ns, shard.stat().st_ino) == before
    if not resilient:
        ledger = gap_registry.read(store)
        assert ledger['parked_candles'] == 99
        assert ledger['missing_candles'] == (second_end - START) // MINUTE - 101
        with pytest.raises(ValueError, match='NATIVE_ANOMALY_RESEARCH_BLOCKED'):
            gap_registry.window(ledger, START, END)


def test_production_catalog_pin_and_daily_substitution(monkeypatch, tmp_path):
    from aql.warehouse import native_anomaly as policy

    assert len(policy.catalog()) == 28
    assert policy.monthly_substitution(
        {'key': KEY.replace('/monthly/', '/daily/'), 'start_ms': START}, policy.catalog(), SYMBOL,
    )
    tampered = tmp_path / 'catalog.json'
    tampered.write_bytes(policy.CATALOG.read_bytes() + b' ')
    monkeypatch.setattr(policy, 'CATALOG', tampered)
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_CATALOG_PIN'):
        policy.catalog()


@pytest.mark.parametrize(('mutate', 'error'), [
    (lambda line: line + ',extra', 'NATIVE_ROW_BOUND_OR_SCHEMA'),
    (lambda line: line.replace(str(START), f'{START}.5'), 'NATIVE_MARKET_FIELDS'),
    (lambda line: line.replace(',4,1,2,3,0', ',4,-1,2,3,0'), 'NATIVE_TIME_OR_MARKET_FIELDS'),
])
def test_defect_does_not_relax_csv_schema_or_market_fields(mutate, error):
    name = KEY.rsplit('/', 1)[1]
    output = BytesIO()
    with ZipFile(output, 'w') as source:
        source.writestr(name[:-4] + '.csv', mutate(f'{START},1,2,1,1,3,{START+1},4,1,2,3,0') + '\n')
    raw = output.getvalue()
    check = f'{seal(raw)}  {name}\n'.encode()
    with pytest.raises(ValueError, match=error):
        _parse_archive(raw, check, KEY, END, symbol=SYMBOL, census_time_defects=True)


@pytest.mark.parametrize('stage', ['wrong_detected', 'registry_write_failure'])
def test_native_transaction_stops_without_publishing_shards(tmp_path, monkeypatch, stage):
    from aql.warehouse.engine import HistoricalWarehouse
    from aql.warehouse.storage import canonical

    raw, checksum = one_bad_archive()
    policy = pin_fixture(monkeypatch, raw, checksum)
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    with store.writer():
        if stage == 'wrong_detected':
            store.write_once(policy.stage_path(KEY, 'detected'), canonical(dict(key=KEY)))
            with pytest.raises(ValueError, match='IMMUTABLE_OBJECT_CONFLICT'):
                policy.process(store, raw, checksum, KEY, END)
        else:
            write_once = store.write_once

            def broken_publish(name, data):
                if str(name).endswith('.native-registered.json'):
                    raise OSError('synthetic registry write failed')
                return write_once(name, data)

            monkeypatch.setattr(store, 'write_once', broken_publish)
            with pytest.raises(OSError, match='registry write failed'):
                policy.process(store, raw, checksum, KEY, END)
        assert not list(store.path('bars').glob('*.sqlite'))
        assert not store.path(policy.stage_path(KEY, 'ingestion_complete')).exists()


def test_archive_identity_and_zip_member_structure():
    name = KEY.rsplit('/', 1)[1]
    for members, error in [
        (('wrong.csv',), 'ZIP_MEMBER_UNSAFE'),
        ((name[:-4] + '.csv', 'second.csv'), 'ZIP_MEMBER_CENSUS'),
    ]:
        output = BytesIO()
        with ZipFile(output, 'w') as source:
            for member in members:
                source.writestr(member, 'synthetic')
        raw = output.getvalue()
        check = f'{seal(raw)}  {name}\n'.encode()
        with pytest.raises(ValueError, match=error):
            _parse_archive(raw, check, KEY, END, symbol=SYMBOL, census_time_defects=True)


def test_holdout_boundary_refuses_before_parsing(monkeypatch):
    from aql.warehouse import native_anomaly as policy
    from aql.warehouse.source import HOST

    touched = []
    monkeypatch.setattr(policy, '_parse_archive', lambda *args, **kwargs: touched.append(True))
    key = KEY.replace('2018-02', '2026-11')
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_HOLDOUT'):
        policy.inspect(b'', b'', key, symbol=SYMBOL, source_url=HOST + key,
                       observed_ms=policy.HOLDOUT_START_MS)
    assert touched == []


def test_rederived_evidence_mismatch_refuses(tmp_path, monkeypatch):
    from aql.warehouse.engine import HistoricalWarehouse

    raw, checksum = one_bad_archive()
    policy = pin_fixture(monkeypatch, raw, checksum)
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    with store.writer():
        policy.process(store, raw, checksum, KEY, END)
    with pytest.raises(ValueError, match='NATIVE_ANOMALY_REDERIVATION_MISMATCH'):
        policy.verify_registered(store, raw, checksum, KEY, END + 1)


@pytest.mark.parametrize('resilient', [False, True])
def test_healthy_vision_archive_completes_existing_partial_shard(tmp_path, monkeypatch, resilient):
    from contextlib import closing
    import sqlite3

    from aql.warehouse.engine import HistoricalWarehouse
    from aql.warehouse.runner import run

    monthly_key = KEY.replace('2018-02', '2018-03')
    daily_key = monthly_key.replace('/monthly/', '/daily/').replace('2018-03.zip', '2018-03-01.zip')
    start, end = archive_window(monthly_key, symbol=SYMBOL)
    _, day_end = archive_window(daily_key, symbol=SYMBOL)
    first = (start, start + MINUTE - 1, 2)
    second = (start + MINUTE, start + 2 * MINUTE - 1, 2)
    raw, checksum = archive([first], key=daily_key)
    store = HistoricalWarehouse(tmp_path, reserve=0, test_root=True, symbol=SYMBOL)
    with store.writer():
        store.import_archive(raw, checksum, daily_key, observed_ms=day_end)

    shard = store.path(store._shard_name(start))

    def stored_bytes():
        with closing(sqlite3.connect(shard.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            db.text_factory = bytes
            return db.execute('SELECT * FROM finalized_bars ORDER BY open_ms').fetchall()

    before = stored_bytes()
    assert len(before) == 1
    source = synthetic_vision({monthly_key: archive([first, second], key=monthly_key)}, monkeypatch)
    result = run(store, source, now_ms=end, continue_on_source_error=resilient,
                 document_gaps=not resilient, admission_check=None if resilient else lambda _: None)
    assert result['status'] == 'BOUNDED_RUN_FINISHED'
    assert result['failures'] == []
    assert result['this_run'][0]['inserted_rows'] == 1
    after = stored_bytes()
    assert len(after) == 2
    assert after[:1] == before
