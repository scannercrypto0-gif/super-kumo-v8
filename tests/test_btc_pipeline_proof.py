"""Generated candles and a temporary warehouse. No publisher traffic."""

import socket
from datetime import datetime, timezone

import pytest

from aql.warehouse import registry
from tests.test_warehouse import fixture, warehouse
from tools import btc_pipeline_proof as proof


@pytest.fixture(autouse=True)
def sockets_denied(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail('pipeline proof attempted a socket')
    monkeypatch.setattr(socket, 'socket', fail)
    monkeypatch.setattr(socket, 'getaddrinfo', fail)


def test_fixed_production_window():
    assert datetime.fromtimestamp(proof.START / 1000, timezone.utc).isoformat() == '2023-04-01T00:00:00+00:00'
    assert datetime.fromtimestamp(proof.END / 1000, timezone.utc).isoformat() == '2023-10-01T00:00:00+00:00'
    assert (proof.END - proof.START) // proof.MINUTE == proof.COUNT == 263520


def test_read_only_proof_leaves_store_and_later_shard_intact(tmp_path, monkeypatch):
    btc = warehouse(tmp_path)
    key = 'data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2023-04-01.zip'
    raw, checksum = fixture(proof.START, key, count=120, changed=50)
    later_key = key.replace('2023-04-01', '2026-11-23')
    later_raw, later_check = fixture(proof.HOLDOUT_START_MS, later_key, count=1, unit=1000)
    with btc.writer():
        btc.import_archive(raw, checksum, key, observed_ms=proof.START + proof.DAY)
        btc.import_archive(later_raw, later_check, later_key,
                           observed_ms=proof.HOLDOUT_START_MS + proof.DAY)
    original_read = btc._existing
    days = []
    def scope(day):
        days.append(day)
        assert day < proof.HOLDOUT_START_MS
        return original_read(day)
    monkeypatch.setattr(btc, '_existing', scope)

    def forbidden(*args, **kwargs):
        pytest.fail('read-only pipeline attempted writer or registry synchronization')
    monkeypatch.setattr(type(btc), 'writer', forbidden)
    monkeypatch.setattr(registry, 'snapshot', forbidden)
    monkeypatch.setattr(proof, 'END', proof.START + 120 * proof.MINUTE)
    monkeypatch.setattr(proof, 'COUNT', 120)

    with pytest.raises(ValueError, match='PIPELINE_HOLDOUT_REFUSED'):
        proof.read_slice(btc, proof.HOLDOUT_START_MS - proof.MINUTE,
                         proof.HOLDOUT_START_MS + proof.MINUTE)
    assert days == []
    result = proof.run(btc)
    assert days == [proof.START, proof.START]
    assert result['status'] == 'PIPELINE_PROOF_ONLY'
    assert result['bar_count'] == 120 and result['internal_gaps_intersection'] == []
    assert result['first_open_ms'] == proof.START
    assert result['last_open_ms'] == proof.END - proof.MINUTE
    assert result['trade_equity_sha256'] == result['repeat_trade_equity_sha256']
    assert result['warehouse_inventory_before'] == result['warehouse_inventory_after']
    assert result['orders'] == 0 and result['trading_authority'] == 'NONE'


def test_scope_and_gap_refuse(tmp_path, monkeypatch):
    target = warehouse(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail('out-of-scope read reached storage')
    monkeypatch.setattr(target, '_existing', forbidden)
    with pytest.raises(ValueError, match='PIPELINE_BTC_WINDOW_SCOPE'):
        proof.read_slice(target, proof.START, proof.END + proof.MINUTE)
    monkeypatch.setattr(target, '_existing', lambda day: [])
    with pytest.raises(ValueError, match='PIPELINE_MINUTE_CENSUS_OR_GAP count=0'):
        proof.read_slice(target, proof.START, proof.START + proof.MINUTE)


def test_ema_decisions_ignore_future_truncation_and_perturbation():
    prices = [20] * 23 + [30] * 25 + [10] * 26 + [40] * 26 + [15] * 26
    bars = []
    for index, price in enumerate(prices):
        opened = proof.START + index * proof.MINUTE
        bars.append((opened, opened + proof.MINUTE - 1, price, price, price, price, 1))
    pivot = 85
    cutoff = bars[pivot - 1][1] + 1
    full_end = bars[-1][1] + 1
    altered = bars[:pivot] + [(b[0], b[1], 99, 100, 98, 99, b[6]) for b in bars[pivot:]]

    def decisions(records, end):
        replay = proof.replay(records, end)
        return [e['decision_snapshot'] for e in replay['opportunities']
                if e['decision_cutoff_ms'] <= cutoff]

    original = decisions(bars, full_end)
    assert {'ENTER_LONG', 'EXIT_LONG'} <= {event['signal'] for event in original}
    assert original == decisions(bars[:pivot], cutoff) == decisions(altered, full_end)


def test_btc_reader_isolated_from_nine_coin_writer(tmp_path):
    root = tmp_path / 'DataWarehouse'
    btc = warehouse(root)
    key = 'data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2023-04-01.zip'
    raw, checksum = fixture(proof.START, key, count=2)
    with btc.writer():
        btc.import_archive(raw, checksum, key, observed_ms=proof.START + proof.DAY)

    end = proof.START + 2 * proof.MINUTE
    expected_slice = proof.read_slice(btc, proof.START, end)
    expected_inventory = proof.inventory(btc)
    reports = tmp_path / 'reports' / 'warehouse-nine-obstacles'
    reports.mkdir(parents=True)
    for symbol in ('ETHUSDT', 'BNBUSDT'):
        alt = warehouse(root, symbol=symbol)
        alt_key = key.replace('BTCUSDT', symbol)
        alt_raw, alt_checksum = fixture(proof.START, alt_key, count=2)
        with alt.writer():
            alt.import_archive(alt_raw, alt_checksum, alt_key, observed_ms=proof.START + proof.DAY)
            (reports / f'{symbol}.json').write_text('{"status":"PARTIAL"}', encoding='utf-8')
            with pytest.raises(ValueError, match='WAREHOUSE_WRITER_BUSY'):
                with btc.writer():
                    pytest.fail('BTC writer acquired the shared lock')
            assert proof.inventory(btc) == expected_inventory
            assert proof.read_slice(btc, proof.START, end) == expected_slice
        assert proof.inventory(btc) == expected_inventory
