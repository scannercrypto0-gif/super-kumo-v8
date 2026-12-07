"""Read-only census of Warehouse quarantine records."""

import json

from . import september_correction as september
from .source import MAX_ZIP
from .storage import need, seal


def recognized_eth_rejection(store, row):
    if store.symbol != september.ETH_SYMBOL:
        return False
    if row.get('schema') == 'aql.warehouse.rejection.v1':
        if ('native_diagnostic' in row
                or row.get('key') != september.ETH_KEY
                or row.get('reason') != 'NATIVE_TIME_OR_MARKET_FIELDS'
                or row.get('source_sha256') != september.ETH_ZIP_PIN
                or row.get('checksum_sha256') != september.ETH_CHECKSUM_PIN):
            return False
    else:
        diagnostic = row.get('native_diagnostic') or row
        if (row.get('key', diagnostic.get('source_key')) != september.ETH_KEY
                or row.get('reason', diagnostic.get('validator_error')) != 'NATIVE_TIME_OR_MARKET_FIELDS'
                or diagnostic.get('source_zip_sha256') != september.ETH_ZIP_PIN
                or diagnostic.get('checksum_sha256') != september.ETH_CHECKSUM_PIN):
            return False
    raw = store.path(f'raw/{september.ETH_ZIP_PIN}.zip')
    checksum = store.path(f'raw/{september.ETH_CHECKSUM_PIN}.CHECKSUM')
    need(raw.stat().st_size <= MAX_ZIP and checksum.stat().st_size <= 512,
         'NINE_ETH_ANOMALY_EVIDENCE_BOUND')
    # Re-derive from retained publisher bytes. The old diagnostic may have
    # failed to localize ETH, but neither it nor its disposition is rewritten.
    september.derive_eth(raw.read_bytes(), checksum.read_bytes())
    return True


def quarantine_census(store):
    total = interrupted = documented = 0
    for path in store.path('quarantine').glob('*.json'):
        need(path.stat().st_size <= 8 * 1024 * 1024, 'NINE_QUARANTINE_BOUND')
        body = path.read_bytes()
        need(path.stem == seal(body), 'NINE_QUARANTINE_DIGEST')
        row = json.loads(body)
        total += 1
        if (row.get('error_type') in {'ConnectionResetError', 'TimeoutError', 'URLError', 'ConnectionAbortedError'}
                or row.get('reason') == 'DOWNLOAD_INTERRUPTED'):
            interrupted += 1
        elif recognized_eth_rejection(store, row):
            documented += 1
    return dict(quarantine_records=total, transport_interruptions=interrupted,
                documented_eth_anomaly_records=documented,
                integrity_quarantine_records=total-interrupted-documented)
