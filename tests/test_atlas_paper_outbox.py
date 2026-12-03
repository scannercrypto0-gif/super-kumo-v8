"""Offline and deterministic notification fixtures."""

from dataclasses import asdict, replace
import json
import socket

import pytest

from aql.observation.contracts import digest
from aql.observation.position_journal import DurablePositionJournal, JournalIntegrityError
from aql.observation.positions import PositionEvent
from tools import atlas_paper_outbox as outbox


@pytest.fixture(autouse=True)
def refuse_socket(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail('offline outbox attempted networking')

    monkeypatch.setattr(socket, 'socket', fail)
    monkeypatch.setattr(socket, 'create_connection', fail)
    monkeypatch.setattr(socket, 'getaddrinfo', fail)


def paper_events():
    return (
        PositionEvent('paper:synthetic', 'entry', 'opened', 110, 119, outbox.RUN_SOURCE,
                      price='5', reason='unapproved free-text payload'),
        PositionEvent('paper:synthetic', 'exit', 'closed', 130, 139, outbox.RUN_SOURCE,
                      price='7', reason='paired modeled close'),
    )


def sealed_report(events, **overrides):
    body = dict(status=outbox.RUN_STATUS, source_class='RETROSPECTIVE_NON_PIT', orders=0,
                trading_authority='NONE', start_ms=100, end_exclusive_ms=150, bar_count=5,
                run_sha256=digest(['synthetic', 'run']), events=[asdict(event) for event in events])
    body.update(overrides)
    return dict(body, report_sha256=digest(body))


def test_journal_and_summary_render_deterministically_with_no_private_fields(tmp_path):
    events = paper_events()
    journal = DurablePositionJournal(tmp_path / 'positions.jsonl')
    for event in events:
        journal.append(event)
    journal_bytes = journal.path.read_bytes()
    report_path = tmp_path / 'report.json'
    report = sealed_report(events)
    report_path.write_text(json.dumps(report), encoding='utf-8')
    destination = tmp_path / 'outbox'
    first = outbox.render_outbox(destination, events=outbox.read_journal(journal.path),
                                 summary=outbox.read_summary(report_path))
    payloads = {p.name: p.read_bytes() for p in destination.glob('*.json')}
    assert len(payloads) == 3 and len(first['message_ids']) == 3
    assert first == outbox.render_outbox(destination, events=reversed(events), summary=report)
    assert payloads == {p.name: p.read_bytes() for p in destination.glob('*.json')}
    assert journal.path.read_bytes() == journal_bytes and outbox.read_summary(report_path) == report
    for name, raw in payloads.items():
        message = json.loads(raw)
        sealed = message.pop('message_sha256')
        assert name == message['message_id'] + '.json' and sealed == digest(message)
        assert message['trading_authority'] == 'NONE' and message['orders'] == 0
        assert message['delivery'] == 'OFFLINE_ONLY'
        assert not {'reason', 'price', 'position_id', 'events'}.intersection(message['payload'])
        assert b'unapproved free-text' not in raw


def test_holdout_and_untrusted_report_fail_before_writing(tmp_path):
    destination = tmp_path / 'outbox'
    events = paper_events()
    with pytest.raises(ValueError, match='OUTBOX_EVENT_HOLDOUT'):
        outbox.render_outbox(destination,
                             events=(*events, replace(events[1], received_ms=outbox.HOLDOUT_START_MS)))
    with pytest.raises(ValueError, match='OUTBOX_REPORT_HOLDOUT'):
        outbox.render_outbox(destination, summary=sealed_report(events, end_exclusive_ms=outbox.HOLDOUT_START_MS + 1))
    with pytest.raises(ValueError, match='OUTBOX_SIMULATION_REPORT_REQUIRED'):
        outbox.render_outbox(destination, summary=sealed_report(events, orders=1))
    altered = dict(sealed_report(events), bar_count=10)
    with pytest.raises(ValueError, match='OUTBOX_REPORT_DIGEST'):
        outbox.render_outbox(destination, summary=altered)
    assert not destination.exists()


def test_reuses_identical_messages_and_refuses_conflicting_identity(tmp_path):
    original, later = paper_events()
    destination = tmp_path / 'outbox'
    outbox.render_outbox(destination, events=[original])
    before = {p.name: p.read_bytes() for p in destination.glob('*.json')}
    changed = replace(original, price='2')
    with pytest.raises(ValueError, match='OUTBOX_MESSAGE_ID_CONFLICT'):
        outbox.render_outbox(destination, events=[later, changed])
    assert {p.name: p.read_bytes() for p in destination.glob('*.json')} == before
    with pytest.raises(ValueError, match='OUTBOX_MESSAGE_ID_CONFLICT'):
        outbox.render_outbox(tmp_path / 'unused', events=[original, changed])
    assert not (tmp_path / 'unused').exists()


def test_recovery_cleans_only_managed_pending_files(tmp_path):
    destination = tmp_path / 'outbox'
    destination.mkdir()
    stale = destination / '.atlas-outbox-pending-abcd1234'
    stale.write_bytes(b'interrupted')
    note = destination / 'owner-note.txt'
    note.write_text('preserve', encoding='utf-8')
    outbox.render_outbox(destination, events=paper_events())
    assert not stale.exists()
    assert note.read_text(encoding='utf-8') == 'preserve'


def test_torn_or_unapproved_journal_refused(tmp_path):
    path = tmp_path / 'positions.jsonl'
    journal = DurablePositionJournal(path)
    event = replace(paper_events()[0], source='not an approved offline source')
    journal.append(event)
    with pytest.raises(ValueError, match='OUTBOX_EVENT_SOURCE'):
        outbox.render_outbox(tmp_path / 'outbox', events=outbox.read_journal(path))
    with path.open('ab') as stream:
        stream.write(b'{')
    with pytest.raises(JournalIntegrityError, match='torn record'):
        outbox.read_journal(path)


@pytest.mark.parametrize('value', (
    'D:/ATLAS/Paper/run.json', 'E:/ATLAS/DataWarehouse/run.json', 'E:/ATLAS/outbox/run.json',
    'E:/ATLAS/reports/../DataWarehouse/run.json', 'E:/ATLAS/reports/run.json:stream',
    '//server/share/run.json', 'E:run.json', 'E:/ATLAS/reports/NUL.txt',
))
def test_owner_paths_refuse_out_of_scope_inputs(value):
    with pytest.raises(ValueError):
        outbox._windows_path(value, output=False)


def test_only_approved_owner_outbox_location():
    assert outbox._windows_path('e:/atlas/OUTBOX', output=True) == outbox.OUTBOX
    with pytest.raises(ValueError, match='OUTBOX_DIRECTORY_REQUIRED'):
        outbox._windows_path('E:/ATLAS/other', output=True)
