"""Verify Cycle 3 source admission against an independently retained pin file."""

import json
from pathlib import Path
import stat

from aql.holdout import HOLDOUT_START_MS
from aql.research.cycle3_census import HEX, _fields
from aql.warehouse.storage import need, seal
from research_wp_r0.aql_warehouse_research_export_v1 import query_export


def verify_detached_source(export, pin_file, *, authority_sha256):
    """Return the verified historical query from the independent authority.

    The expected authority digest must arrive through independent custody.
    The adapter packet is never an input to this function. The detached
    export only establishes retrospective observation bounds, so this
    function does not promote those bounds to historical arrival evidence.
    """
    return _read_admission(export, pin_file, authority_sha256)[0]


def _read_admission(export, pin_file, authority_sha256):
    need(type(authority_sha256) is str and HEX.fullmatch(authority_sha256),
         'CYCLE3_AUTHORITY_PIN_REQUIRED')
    pin_file = Path(pin_file).absolute()
    for component in (pin_file, *pin_file.parents):
        info = component.lstat()
        need(not stat.S_ISLNK(info.st_mode)
             and not getattr(info, 'st_file_attributes', 0) & 0x400,
             'CYCLE3_AUTHORITY_PATH')
    info = pin_file.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'CYCLE3_AUTHORITY_PATH')
    with pin_file.open('rb') as handle:
        raw = handle.read(4 * 1024 * 1024 + 1)
    need(len(raw) <= 4 * 1024 * 1024 and seal(raw) == authority_sha256, 'CYCLE3_AUTHORITY_PIN_MISMATCH')
    authority = json.loads(raw)
    optional = ' decision_evidence' if isinstance(authority, dict) and 'decision_evidence' in authority else ''
    _fields(authority, 'schema source_bytes_sha256 registry_sha256 dataset_id source_version '
            'query_sha256 symbol interval start_ms end_ms cutoff_ms factory_pins' + optional, 'CYCLE3_AUTHORITY_SHAPE')
    need(authority['schema'] == 'aql.cycle3.source-authority.v1'
         and authority['symbol'] == 'BTCUSDT' and authority['interval'] == '15m'
         and all(type(authority[key]) is int for key in ('start_ms', 'end_ms', 'cutoff_ms'))
         and 0 <= authority['start_ms'] < authority['end_ms']
         <= authority['cutoff_ms'] < HOLDOUT_START_MS, 'CYCLE3_AUTHORITY_SCOPE')
    query = query_export(export, expected_sha256=authority['source_bytes_sha256'],
                         max_end_ms=authority['end_ms'])
    expected = dict(manifest_integrity_sha256=authority['registry_sha256'],
                    dataset_id=authority['dataset_id'], version=authority['source_version'],
                    query_sha256=authority['query_sha256'], start_ms=authority['start_ms'],
                    end_exclusive_ms=authority['end_ms'], decision_cutoff_ms=authority['cutoff_ms'])
    need(all(query[key] == value for key, value in expected.items()), 'CYCLE3_SOURCE_PIN_MISMATCH')
    return query, authority


def verify_factory_handoff(packet, export, pin_file, *, authority_sha256):
    """Apply independent custody checks before the existing Factory verifier."""
    from research_wp_r0.aql_factory_h_generic_signal_adapter_v1 import _verified

    query, authority = _read_admission(export, pin_file, authority_sha256)
    pins = authority['factory_pins']
    fields = ('strategy_definition_sha256 strategy_plugin_sha256 config_sha256 '
              'scanner_policy_sha256 scanner_evaluator_code_sha256 factory_code_sha256')
    _fields(pins, fields, 'CYCLE3_FACTORY_PINS')
    need(type(packet) is dict and packet.get('core_query') == query,
         'CYCLE3_FACTORY_SOURCE_MISMATCH')
    need(all(type(pin) is str and HEX.fullmatch(pin) and packet.get(key) == pin
             for key, pin in pins.items()), 'CYCLE3_FACTORY_PIN_MISMATCH')
    return _verified(packet)
