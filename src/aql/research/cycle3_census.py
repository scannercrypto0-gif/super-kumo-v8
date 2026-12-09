"""Cycle 3 opportunity commitment over independently pinned BTC 15m evidence.

The caller supplies pins from the independent evidence store. An input hash
establishes byte identity; this module does not authenticate the exporter.
The producer accepts only market evidence and an opportunity definition.
"""

import json
import re

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need, seal

STEP = 15 * 60_000
HEX = re.compile(r'[0-9a-f]{64}')
SAFETY = {'holdout_start_ms': HOLDOUT_START_MS, 'orders': 0, 'trading_authority': 'NONE'}


def _sealed(value, pin):
    need(type(pin) is str and HEX.fullmatch(pin) is not None
         and seal(canonical(value)) == pin, 'CYCLE3_PIN_MISMATCH')


def _fields(value, fields, reason):
    need(type(value) is dict and set(value) == set(fields.split()), reason)


def produce(source, source_pin, definition, definition_pin):
    """Enumerate one independently defined decision per eligible candle and direction."""
    _sealed(source, source_pin)
    _sealed(definition, definition_pin)
    _fields(source, 'schema symbol interval source_identity source_version evidence_class candles',
            'CYCLE3_SOURCE_SHAPE')
    _fields(definition, 'schema warmup_start_ms start_ms end_ms decision_delay_ms directions',
            'CYCLE3_DEFINITION_SHAPE')
    need(source['schema'] == 'aql.cycle3.market-evidence.v1'
         and source['symbol'] == 'BTCUSDT' and source['interval'] == '15m'
         and source['evidence_class'] in ('RETROSPECTIVE_NON_PIT', 'SYNTHETIC_TEST')
         and all(type(source[k]) is str and source[k] for k in ('source_identity', 'source_version')),
         'CYCLE3_SOURCE_SCOPE')
    warmup, start, end, delay = (definition[k] for k in (
        'warmup_start_ms', 'start_ms', 'end_ms', 'decision_delay_ms'))
    directions = definition['directions']
    need(definition['schema'] == 'aql.cycle3.opportunity-definition.v1'
         and all(type(t) is int for t in (warmup, start, end, delay))
         and 0 <= warmup <= start < end and 0 <= delay < STEP
         and end + delay < HOLDOUT_START_MS and warmup % STEP == start % STEP == end % STEP == 0
         and (end - warmup) // STEP <= 10_080
         and type(directions) is list and bool(directions)
         and all(d in ('LONG', 'SHORT') for d in directions)
         and len(set(directions)) == len(directions), 'CYCLE3_DEFINITION_SCOPE')
    candles = source['candles']
    need(type(candles) is list and len(candles) <= (end - warmup) // STEP,
         'CYCLE3_CANDLE_CENSUS')
    by_open = {}
    for row in candles:
        _fields(row, 'open_ms event_time available_at observation_sha256 source_confirmed_close completeness',
                'CYCLE3_CANDLE_SHAPE')
        opened, event, arrival = (row[k] for k in ('open_ms', 'event_time', 'available_at'))
        observation = row['observation_sha256']
        need(type(opened) is int and warmup <= opened < end and opened % STEP == 0
             and opened not in by_open and type(event) is int and opened <= event < HOLDOUT_START_MS
             and (arrival is None or type(arrival) is int and event <= arrival)
             and type(observation) is str and HEX.fullmatch(observation) is not None
             and type(row['source_confirmed_close']) is bool
             and row['completeness'] in ('COMPLETE', 'INCOMPLETE', 'GAP_AFFECTED'),
             'CYCLE3_CANDLE_IDENTITY_OR_TIME')
        by_open[opened] = row

    opportunities, exclusions = [], []
    for opened in range(warmup, end, STEP):
        cutoff = opened + STEP + delay
        row = by_open.get(opened)
        if row is None:
            reason = 'UNAVAILABLE_MISSING_CANDLE'
        elif not row['source_confirmed_close'] or row['completeness'] != 'COMPLETE':
            reason = 'UNAVAILABLE_INCOMPLETE_OR_GAP_AFFECTED'
        elif row['available_at'] is None or row['available_at'] > cutoff:
            reason = 'UNAVAILABLE_AT_DECISION_CUTOFF'
        elif row['event_time'] < opened + STEP - 1:
            raise ValueError('CYCLE3_CLOSE_TIME')
        elif opened < start:
            reason = 'WARMUP_EXCLUDED'
        else:
            reason = None
        if reason:
            exclusions.append({'open_ms': opened, 'decision_cutoff': cutoff, 'reason': reason,
                               'observation_sha256': row['observation_sha256'] if row else None})
            continue
        for direction in sorted(directions):
            body = dict(definition_sha256=definition_pin, source_identity=source['source_identity'],
                        source_version=source['source_version'], observation_sha256=row['observation_sha256'],
                        open_ms=opened, event_time=row['event_time'], available_at=row['available_at'],
                        decision_cutoff=cutoff, direction=direction)
            opportunities.append(dict(body, opportunity_id=seal(canonical(body))))

    ids = [row['opportunity_id'] for row in opportunities]
    return dict(schema='aql.cycle3.opportunity-census.v1', **SAFETY,
                source_sha256=source_pin, definition_sha256=definition_pin,
                evidence_class=source['evidence_class'], opportunities=opportunities,
                count=len(ids), population_sha256=seal(canonical(ids)), exclusions=exclusions)


def reconcile(census, census_pin, *, source, source_pin, definition, definition_pin, decisions, evidence_objects=None, engine_deliveries=None):
    """Reproduce the independently pinned population and account for every ID."""
    _sealed(census, census_pin)
    need(census == produce(source, source_pin, definition, definition_pin), 'CYCLE3_CENSUS_DRIFT')
    need(type(decisions) is list, 'CYCLE3_DECISIONS_REQUIRED')
    population = {row['opportunity_id'] for row in census['opportunities']}
    seen = {}
    by_id = {row['opportunity_id']: row for row in census['opportunities']}
    evidence_objects = {} if evidence_objects is None else evidence_objects
    for row in decisions:
        _fields(row, 'opportunity_id disposition reason evidence_sha256', 'CYCLE3_DISPOSITION_SHAPE')
        identity = row['opportunity_id']
        evidence = row['evidence_sha256']
        need(type(identity) is str and identity in population, 'CYCLE3_EXTRA')
        need(identity not in seen, 'CYCLE3_DUPLICATE')
        need(row['disposition'] in ('ACCEPTED', 'REJECTED', 'DEFERRED', 'UNRESOLVED')
             and type(row['reason']) is str and bool(row['reason'].strip())
             and type(evidence) is str and HEX.fullmatch(evidence) is not None,
             'CYCLE3_DISPOSITION_EVIDENCE')
        decision_raw = evidence_objects.get(evidence)
        need(type(decision_raw) is bytes and seal(decision_raw) == evidence, 'CYCLE3_DECISION_BYTES')
        decision = json.loads(decision_raw)
        _fields(decision, 'schema opportunity_id disposition reason delivery_sha256', 'CYCLE3_DECISION_EVIDENCE')
        need(decision['schema'] == 'aql.cycle3.decision-evidence.v1'
             and all(decision[key] == row[key] for key in ('opportunity_id', 'disposition', 'reason')),
             'CYCLE3_DECISION_EVIDENCE')
        delivery_pin = decision['delivery_sha256']
        need(type(delivery_pin) is str and HEX.fullmatch(delivery_pin), 'CYCLE3_DELIVERY_PIN')
        delivery_raw = evidence_objects.get(delivery_pin)
        need(type(delivery_raw) is bytes and seal(delivery_raw) == delivery_pin, 'CYCLE3_DELIVERY_BYTES')
        delivery = json.loads(delivery_raw)
        opportunity = by_id[identity]
        expected = dict(schema='aql.cycle3.delivery-evidence.v1', opportunity_id=identity,
                        observation_sha256=opportunity['observation_sha256'],
                        decision_cutoff=opportunity['decision_cutoff'])
        if engine_deliveries is not None:
            need(identity in engine_deliveries, 'CYCLE3_ENGINE_DELIVERY_MISSING')
            expected.update(schema='aql.cycle3.delivery-evidence.v2', engine=engine_deliveries[identity])
        need(delivery == expected, 'CYCLE3_DELIVERY_EVIDENCE')
        seen[identity] = row
    rows = [
        seen.get(identity) or dict(opportunity_id=identity, disposition='UNRESOLVED',
                                   reason='NO_DISPOSITION_IN_SUPPLIED_EVIDENCE',
                                   evidence_sha256=seal(canonical(decisions)))
        for identity in (row['opportunity_id'] for row in census['opportunities'])
    ]
    partial = (any(row['disposition'] in ('UNRESOLVED', 'DEFERRED') for row in rows)
               or any(row['reason'].startswith('UNAVAILABLE') for row in census['exclusions']))
    return dict(schema='aql.cycle3.reconciliation.v1', **SAFETY, census_sha256=census_pin,
                decisions_sha256=seal(canonical(decisions)), dispositions=rows,
                status='PARTIAL' if partial else 'PASS')


def read_evidence_objects(root, pins):
    """Load explicitly pinned decision and delivery objects from a confined directory."""
    from pathlib import Path
    import stat

    root = Path(root)
    need(root.is_absolute() and '..' not in root.parts, 'CYCLE3_EVIDENCE_ROOT')
    for component in (root, *root.parents):
        info = component.lstat()
        need(stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'CYCLE3_EVIDENCE_ROOT')
    need(type(pins) is list and len(pins) <= 40_320, 'CYCLE3_EVIDENCE_LIMIT')
    objects = {}
    for pin in pins:
        need(type(pin) is str and HEX.fullmatch(pin) and pin not in objects, 'CYCLE3_EVIDENCE_PIN')
        path = root / (pin + '.json')
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'CYCLE3_EVIDENCE_PATH')
        with path.open('rb') as handle:
            raw = handle.read(8193)
        need(0 < len(raw) <= 8192 and seal(raw) == pin, 'CYCLE3_EVIDENCE_PIN')
        objects[pin] = raw
    return objects
