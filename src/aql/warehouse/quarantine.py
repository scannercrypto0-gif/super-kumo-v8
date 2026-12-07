"""Read-only census of Warehouse quarantine records."""

import json

from . import september_correction as september
from .source import MAX_ZIP
from .storage import need, seal


def recognized_eth_rejection(store, row):
    if store.symbol != september.ETH_SYMBOL:
        return False
    from .native_anomaly import ETH_DECEMBER_KEY
    if row.get('key') == ETH_DECEMBER_KEY:
        return _recognized_eth_december(warehouse=store, row=row)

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


def _recognized_eth_december(*, warehouse, row):
    from .native_anomaly import catalog, eth_december_evidence

    if row.get('reason') != 'NATIVE_TIME_OR_MARKET_FIELDS':
        return False
    pins = catalog()[row['key']]
    diagnostic = None
    if row.get('schema') == 'aql.warehouse.rejection.v1':
        observed = row.get('observed_ms')
        if ('native_diagnostic' in row or row.get('source_sha256') != pins['zip_sha256']
                or row.get('checksum_sha256') != pins['checksum_object_sha256']
                or row.get('policy_ref') != 'STRICT_NATIVE_VALIDATION'
                or row.get('trading_authority') != 'NONE' or type(observed) is not int):
            return False
    elif 'schema' not in row and row.get('error_type') == 'ValueError':
        diagnostic = row.get('native_diagnostic')
        if (type(diagnostic) is not dict or diagnostic.get('source_key') != row['key']
                or diagnostic.get('source_zip_sha256') != pins['zip_sha256']
                or diagnostic.get('checksum_sha256', pins['checksum_object_sha256'])
                   != pins['checksum_object_sha256']
                or diagnostic.get('member_sha256') != pins['csv_sha256']):
            return False
        from .source import archive_window
        # Parsing requires a closed period. The archive endpoint is a bound,
        # and is never published as the time of an observation.
        observed = archive_window(row['key'], symbol=warehouse.symbol)[1]
    else:
        return False

    try:
        facts, reproduced = eth_december_evidence(warehouse, observed)
    except (OSError, ValueError):
        return False
    if diagnostic is None:
        return True
    counts = {key: facts[key] for key in ('close_failures', 'offgrid_failures')}
    if any(diagnostic.get(key) != value for key, value in counts.items()):
        return False
    # Require the diagnostic summary, including first failure, to match the
    # re-derived native report. Retained full failure lists must match exactly.
    summary = ('status', 'validator_error', 'trading_authority', 'source_class',
               'rows_imported', 'member_bytes', 'source_rows', 'failed_rows',
               'first_failure', 'source_open_time_gaps')
    return (all(key in diagnostic and diagnostic[key] == reproduced[key] for key in summary)
            and ('failures' not in diagnostic or diagnostic['failures'] == reproduced['failures']))
