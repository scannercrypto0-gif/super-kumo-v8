"""One generated BTC source through the native readers, real Paper and Core WAIT."""

from argparse import Namespace
from copy import deepcopy
from datetime import datetime, timezone
import json
import socket

import pytest

from aql.observation.contracts import digest
from research_wp_r0.aql_core_h_research_secretary_v1 import read_generic_research_result_route
from research_wp_r0.aql_warehouse_research_export_v1 import query_export
from tests.paper_sim.test_atlas_paper_runner import qualified_job
from tests.test_warehouse import warehouse
from tools import atlas_paper_report_bridge, atlas_paper_runner, btc_research_backtest
from tools.atlas_017_owner_one_shot import execute
from tools.atlas_holdout import HOLDOUT_START_MS


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail('synthetic integration attempted network access')

    monkeypatch.setattr(socket, 'socket', denied)
    monkeypatch.setattr(socket, 'getaddrinfo', denied)


def test_synthetic_warehouse_to_paper_journal_and_secretary_wait(qualified_job, tmp_path):
    job, output = qualified_job
    source = warehouse(job['warehouse_root'])
    start, end = job['start_ms'], job['end_ms']
    before = btc_research_backtest.inventory(source)

    research = btc_research_backtest.run(source, start=start, end=end)
    assert research['orders'] == 0 and research['trading_authority'] == 'NONE'
    assert research['warehouse_inventory_before'] == research['warehouse_inventory_after'] == before

    journal_path = output / 'btc-paper-position-events.jsonl'
    unauthorized = dict(job, registration_sha256='0' * 64)
    with pytest.raises(ValueError, match='FORWARD_FILE_PIN'):
        atlas_paper_runner._run(unauthorized, source, dry_run=False)
    assert not journal_path.exists()
    dry = atlas_paper_runner._run(job, source, dry_run=True)
    assert not journal_path.exists()
    assert dry == atlas_paper_runner._run(job, source, dry_run=False)
    assert dry['bar_count'] * 15 == research['bar_count']
    assert dry['warehouse_inventory_before'] == dry['warehouse_inventory_after'] == before

    opening = next(event for event in dry['events'] if event['kind'] == 'opened')
    entry = json.loads(opening['reason'])
    assert start <= entry['decision_ms'] < opening['event_ms'] < end
    assert opening['event_ms'] == entry['decision_ms'] + 1
    assert entry['market_state']['as_of_ms'] == entry['decision_ms']
    assert entry['orders'] == 0 and entry['trading_authority'] == 'NONE'
    assert any(event['kind'] == 'closed' for event in dry['events'])

    report_pin = dry['report_sha256']
    readback = atlas_paper_report_bridge.reconcile(dry, journal_path, expected_report_sha256=report_pin)
    assert readback['event_count'] == len(dry['events'])
    assert readback['orders'] == 0 and readback['trading_authority'] == 'NONE'
    assert digest({k: v for k, v in readback.items() if k != 'receipt_sha256'}) == readback['receipt_sha256']
    assert dry == atlas_paper_runner._run(job, source, dry_run=False)
    assert atlas_paper_report_bridge.reconcile(dry, journal_path,
                                              expected_report_sha256=report_pin) == readback

    # An independently pinned report still cannot invent a durable event.
    false_report = deepcopy(dry)
    false_report['events'][-1]['event_id'] = 'invented-settlement'
    false_report['report_sha256'] = digest({
        k: v for k, v in false_report.items() if k != 'report_sha256'})
    with pytest.raises(ValueError, match='REPORT_DURABLE_EVENT_MISMATCH'):
        atlas_paper_report_bridge.reconcile(false_report, journal_path,
                                             expected_report_sha256=false_report['report_sha256'])
    crossed = dict(dry, end_exclusive_ms=HOLDOUT_START_MS + atlas_paper_runner.STEP)
    crossed['report_sha256'] = digest({k: v for k, v in crossed.items() if k != 'report_sha256'})
    with pytest.raises(ValueError, match='REPORT_HOLDOUT_OR_WINDOW'):
        atlas_paper_report_bridge.reconcile(crossed, tmp_path / 'not-opened.jsonl',
                                             expected_report_sha256=crossed['report_sha256'])

    # The existing Core/Secretary route takes a Native exported research
    # result from this same warehouse and strategy. Paper status is not input
    # to that route and never becomes a Core ACK or approval.
    registry_sha = source.report()['registry']['snapshot_sha256']
    args = Namespace(detached_root=source.root, export=None, export_sha256=None,
                     registry_sha256=registry_sha,
                     custody_reference='GENERATED_SAME_WAREHOUSE_RESEARCH_FIXTURE',
                     rights_reference='GENERATED_OFFLINE_TEST_ONLY',
                     allowed_start_ms=start, allowed_end_ms=end,
                     valid_until_ms=int(datetime.now(timezone.utc).timestamp() * 1000) + 3_600_000,
                     holdout_start_ms=HOLDOUT_START_MS, output=tmp_path / 'core-research',
                     preflight_only=False)
    core = execute(args)
    assert core['strategy_sha256'] == job['definition']['digest']
    query = query_export(args.output / 'exports' / 'native-query.json',
                         expected_sha256=core['export_sha256'], max_end_ms=HOLDOUT_START_MS)
    assert query['query_sha256'] == core['query_sha256']
    assert (query['start_ms'], query['end_exclusive_ms']) == (start, end)
    assert query['required_bar_count'] == dry['bar_count']
    assert core['secretary_status'] == 'WAIT_RESEARCH_REVIEW' and core['orders'] == 0
    secretary_root = args.output / 'results' / core['experiment_id'] / 'secretary'
    wait = read_generic_research_result_route(secretary_root, core['experiment_id'])
    assert wait['receipt_sha256'] == core['secretary_route_sha256']
    assert wait['paper'] == 'NOT_ACTIVATED' and wait['trading_authority'] == 'NONE'
    assert wait['source_ack_sha256'] is None and wait['strategy_approval_sha256'] is None
    assert wait['factory_consumer_ack_sha256'] is None and wait['f5_approval'] == 'NOT_GRANTED'
    assert btc_research_backtest.inventory(source) == before
    assert atlas_paper_report_bridge.reconcile(dry, journal_path,
                                              expected_report_sha256=report_pin) == readback


def test_invalid_external_report_pin_refuses_before_journal_access(tmp_path):
    journal = tmp_path / 'btc-paper-position-events.jsonl'
    with pytest.raises(ValueError, match='REPORT_EXTERNAL_PIN'):
        atlas_paper_report_bridge.reconcile({}, journal, expected_report_sha256='0' * 64)
    assert not journal.exists()
