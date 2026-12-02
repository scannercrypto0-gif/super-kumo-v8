"""Observe exact immutable Daily proofs; default route never imports or opens DBs.

Standalone revalidation preserves unknown historical import-completion times.
publish_observation can also be used by the native import completion callback.
Neither observation proves current worker health or current live Registry head.
The explicit --import-retained mode is a separate new-admission operation using
the existing native importer. It refuses committed sources; never use it for
report repair. No network acquisition or scheduler change is implemented.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
import time

if __package__:
    from tools import atlas_early_observation as early
    from tools import atlas_ops_watchdog as wd
    from tools.atlas_mcp_refresh import atomic_new
    from tools.atlas_producer_report_adapter import _daily_source_link, daily_status, status_config
else:
    # Direct script execution puts tools/ on sys.path, without the repository root.
    repo_root = str(Path(__file__).resolve().parents[1])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    import atlas_early_observation as early
    import atlas_ops_watchdog as wd
    from atlas_mcp_refresh import atomic_new
    from atlas_producer_report_adapter import _daily_source_link, daily_status, status_config

from tools.atlas_holdout import required_holdout

SCHEMA = 'aql.daily.metadata-observation.v2'
MAX_PROOF = 1024 * 1024


def exact_json(path, pin, *, bound=MAX_PROOF):
    early.require(type(pin) is str and wd.HEX64.fullmatch(pin), 'DAILY_STATUS_INPUT_PIN')
    doc, actual, _ = early.read_bounded(path, bound)
    early.require(actual == pin and actual == wd.digest(wd.canonical(doc)),
                  'DAILY_STATUS_INPUT_DIGEST_OR_ENCODING')
    return doc


def publish_observation(*, original_path, original_sha256, catalog_path, catalog_sha256,
        warehouse_path, warehouse_sha256, registry_path, registry_sha256,
        source_code_sha256, source_config_sha256, output_root, protected_roots,
        sequence, completion=None, clock=lambda: time.time_ns() // 1_000_000, _isolation_token=None, _isolation_directory=None):
    root = early.checked_root(output_root, 'DAILY_STATUS_OUTPUT_ROOT')
    early.require(type(protected_roots) is list and protected_roots, 'DAILY_STATUS_PROTECTED_ROOTS')
    for value in protected_roots:
        p = Path(value).resolve()
        early.require(root != p and root not in p.parents and p not in root.parents,
                      'DAILY_STATUS_PROTECTED_OVERLAP')
    early.require(type(sequence) is int and 0 <= sequence < 10**12, 'DAILY_STATUS_SEQUENCE')
    original = exact_json(original_path, original_sha256, bound=8192)
    catalog = exact_json(catalog_path, catalog_sha256, bound=8192)
    warehouse = exact_json(warehouse_path, warehouse_sha256)
    # Registry pin is its internal seal; its file remains canonical and bounded.
    registry, _, _ = early.read_bounded(registry_path, MAX_PROOF)
    wd.registry_view(registry)
    early.require(registry['snapshot_sha256'] == registry_sha256, 'DAILY_STATUS_REGISTRY_PIN')
    readback = clock()
    pins = dict(code_sha256=source_code_sha256, config_sha256=source_config_sha256)
    _daily_source_link(original, registry, pins, readback, historical=True)
    early.require(catalog == original['source_receipt']
                  and warehouse_sha256 == original['receipt_sha256']
                  and warehouse.get('schema') == 'aql.research.warehouse-report.v1'
                  and warehouse.get('status') == 'DAILY_RETAINED_IMPORT_FINISHED'
                  and warehouse.get('trading_authority') == 'NONE'
                  and warehouse.get('registry') == registry,
                  'DAILY_STATUS_WAREHOUSE_BINDING')
    early.require(type(warehouse.get('this_run')) is list, 'DAILY_STATUS_IMPORT_LIST')
    matches = [item for item in warehouse['this_run']
               if type(item) is dict and item.get('key') == original['source_key']]
    early.require(matches == [original['import_receipt']]
                  and type(matches[0].get('conflicts')) is int and matches[0]['conflicts'] == 0,
                  'DAILY_STATUS_IMPORT_BINDING')
    kind = 'IMPORT_COMPLETION' if completion is not None else 'COMMITTED_EVIDENCE_REVALIDATION'
    body = dict(schema=SCHEMA, lane='DAILY', evidence_kind=kind,
        status='COMMITTED_METADATA_VERIFIED', observation_scope='PINNED_IMMUTABLE_METADATA_ONLY',
        original_report=original, original_report_sha256=original_sha256,
        source_catalog_sha256=catalog_sha256, warehouse_report_sha256=warehouse_sha256,
        registry_sha256=registry_sha256, registry_watermark=registry['event_watermark'],
        source_code_sha256=source_code_sha256, source_config_sha256=source_config_sha256,
        import_started_ms=completion.get('import_started_ms') if completion else None,
        import_returned_ms=completion.get('import_returned_ms') if completion else None,
        registry_observed_ms=readback, observation_ms=clock(), published_ms=clock(), sequence=sequence,
        code_sha256=wd.digest(Path(__file__).read_bytes()), source_class='RETROSPECTIVE_NON_PIT',
        current_registry_state='NOT_ATTESTED', worker_health='UNKNOWN',
        source_mutations=0, network_calls=0, trading_authority='NONE')
    body['config_sha256'] = wd.digest(wd.canonical(status_config(body)))
    body['producer_identity'] = wd.digest(('daily-status-v2:' + body['config_sha256']).encode())[:16]
    body['report_sha256'] = wd.digest(wd.canonical(body))
    expected = {k: body[k] for k in ('code_sha256', 'config_sha256', 'source_code_sha256', 'source_config_sha256')}
    # Reuse the consumer contract before publishing. Never relabel v1 evidence.
    daily_status(body, registry, expected, body['published_ms'])
    early.require(len(wd.canonical(body)) <= 8192, 'DAILY_STATUS_OUTPUT_BOUND')
    path = early.require_direct_child(root / f"daily-{body['producer_identity']}-{sequence:015d}.json",
                                     root, 'DAILY_STATUS_OUTPUT_ESCAPE')
    if _isolation_token is None:
        digest = atomic_new(path, body)
    else:
        early.require(type(_isolation_token) is str and re.fullmatch(r'[0-9a-f]{32}', _isolation_token),
                      'DAILY_STATUS_ISOLATION_TOKEN')
        owned = early.checked_root(_isolation_directory, 'DAILY_STATUS_ISOLATION_DIRECTORY')
        early.require(owned.parent == root and owned.name == '.optional-report-' + _isolation_token + '.d',
                      'DAILY_STATUS_ISOLATION_DIRECTORY')
        pending = owned / 'pending'
        fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(wd.canonical(body)); stream.flush(); os.fsync(stream.fileno())
            os.link(pending, path)
        finally:
            pending.unlink(missing_ok=True)
        digest = wd.digest(wd.canonical(body))
    return dict(schema='aql.daily.metadata-observation-result.v2', name=path.name, sha256=digest,
        producer_pins=expected, producer_identity=body['producer_identity'],
        original_report_sha256=original_sha256, evidence_kind=kind,
        observation_ms=body['observation_ms'], worker_health='UNKNOWN', source_mutations=0,
        current_registry_state='NOT_ATTESTED', trading_authority='NONE')


def observe_new_import(*, warehouse_root, archive, source_day_ms, zip_sha256, checksum_sha256,
        source_code_sha256, source_config_sha256, output_root, protected_roots, sequence,
        clock=lambda: time.time_ns() // 1_000_000):
    # This function is never reached by the default report-only entry point.
    from aql.warehouse import daily
    from aql.warehouse.engine import DAY, HistoricalWarehouse

    early.require(type(source_day_ms) is int and source_day_ms + DAY <= required_holdout(),
                  'DAILY_STATUS_HOLDOUT_SCOPE')
    root = early.checked_root(output_root, 'DAILY_STATUS_OUTPUT_ROOT')
    protected = early.checked_root(warehouse_root, 'DAILY_STATUS_EXISTING_WAREHOUSE')
    early.require((protected / 'catalog' / 'warehouse-policy.json').is_file(),
                  'DAILY_STATUS_EXISTING_WAREHOUSE')
    early.require(type(sequence) is int and 0 <= sequence < 10**12, 'DAILY_STATUS_SEQUENCE')
    early.require(type(protected_roots) is list and protected_roots, 'DAILY_STATUS_PROTECTED_ROOTS')
    for value in protected_roots:
        p = Path(value).resolve()
        early.require(root != p and p not in root.parents and root not in p.parents,
                      'DAILY_STATUS_PROTECTED_OVERLAP')
    early.require(protected in [Path(p).resolve() for p in protected_roots], 'DAILY_STATUS_WAREHOUSE_PROTECTION')
    early.require(root != protected and protected not in root.parents and root not in protected.parents,
                  'DAILY_STATUS_PROTECTED_OVERLAP')
    config = wd.digest(wd.canonical(dict(day=source_day_ms, zip=zip_sha256, checksum=checksum_sha256)))
    early.require(source_code_sha256 == wd.digest(Path(daily.__file__).read_bytes())
                  and source_config_sha256 == config, 'DAILY_STATUS_IMPORT_EXTERNAL_PINS')
    # Native completion is returned before any optional observation job.
    report = daily.import_one_retained(HistoricalWarehouse(warehouse_root), archive,
        source_day_ms=source_day_ms, expected_zip_sha256=zip_sha256,
        expected_checksum_sha256=checksum_sha256, observed_ms=clock(),
        report_root=root, capture_completion=True)
    result = dict(operation_scope='NATIVE_IMPORT_THEN_METADATA_OBSERVATION',
        native_import_performed=True, native_status=report['status'],
        warehouse_receipt_sha256=report['warehouse_receipt_sha256'],
        completion_timing=report['completion_timing'],
        status_observation_source_mutations=0, trading_authority='NONE')
    publication = report.get('optional_publication', {}).get('final', {})
    published = publication.get('result', {})
    if publication.get('status') != 'PUBLISHED' or not published.get('sha256'):
        return dict(result, status='NATIVE_COMMITTED_OPTIONAL_STATUS_DEGRADED',
                    optional_publication=publication)
    try:
        from aql.optional_report import OptionalReportIsolation
        worker = OptionalReportIsolation()
        kwargs = dict(original_path=str(root / published['name']), original_sha256=published['sha256'],
            catalog_path=str(protected / 'catalog' / (zip_sha256 + '.json')),
            catalog_sha256=report['source_catalog_file_sha256'],
            warehouse_path=str(protected / 'receipts' / (report['warehouse_receipt_sha256'] + '.json')),
            warehouse_sha256=report['warehouse_receipt_sha256'],
            registry_path=str(protected / 'catalog' / 'registry' / ('snapshot-' + report['registry']['snapshot_sha256'] + '.json')),
            registry_sha256=report['registry']['snapshot_sha256'],
            source_code_sha256=source_code_sha256, source_config_sha256=source_config_sha256,
            output_root=str(root), protected_roots=[str(p) for p in protected_roots], sequence=sequence,
            completion=report['completion_timing'])
        worker.submit('daily_status', kwargs)
        worker.close()
        return dict(result, status='NATIVE_COMMITTED_OPTIONAL_STATUS_' + worker.health['status'],
                    optional_observation=worker.health)
    except Exception:
        return dict(result, status='NATIVE_COMMITTED_OPTIONAL_STATUS_DEGRADED',
                    optional_observation=dict(status='DEGRADED', reason='OPTIONAL_STATUS_UNAVAILABLE'))



def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('original', 'catalog', 'warehouse', 'registry'):
        p.add_argument('--' + name, type=Path)
        p.add_argument('--' + name + '-sha256')
    p.add_argument('--import-retained', action='store_true')
    p.add_argument('--warehouse-root', type=Path)
    p.add_argument('--archive', type=Path)
    p.add_argument('--source-day-ms', type=int)
    p.add_argument('--zip-sha256')
    p.add_argument('--checksum-sha256')
    p.add_argument('--source-code-sha256', required=True)
    p.add_argument('--source-config-sha256', required=True)
    p.add_argument('--output-root', type=Path, required=True)
    p.add_argument('--protected-root', type=Path, action='append', required=True)
    p.add_argument('--sequence', type=int, required=True)
    a = p.parse_args()
    if a.import_retained:
        early.require(all(getattr(a, k) is not None for k in ('warehouse_root', 'archive',
            'source_day_ms', 'zip_sha256', 'checksum_sha256'))
            and all(getattr(a, k) is None for k in ('original', 'catalog', 'warehouse', 'registry',
                'original_sha256', 'catalog_sha256', 'warehouse_sha256', 'registry_sha256')),
            'DAILY_STATUS_IMPORT_ARGS')
        result = observe_new_import(warehouse_root=a.warehouse_root, archive=a.archive,
            source_day_ms=a.source_day_ms, zip_sha256=a.zip_sha256, checksum_sha256=a.checksum_sha256,
            source_code_sha256=a.source_code_sha256, source_config_sha256=a.source_config_sha256,
            output_root=a.output_root, protected_roots=a.protected_root, sequence=a.sequence)
        print(json.dumps(result, sort_keys=True))
        return
    early.require(all(getattr(a, k) is not None for k in ('original', 'catalog', 'warehouse', 'registry'))
                  and all(getattr(a, k) is None for k in ('warehouse_root', 'archive', 'source_day_ms',
                      'zip_sha256', 'checksum_sha256')), 'DAILY_STATUS_REVALIDATION_ARGS')
    result = publish_observation(original_path=a.original, original_sha256=a.original_sha256,
        catalog_path=a.catalog, catalog_sha256=a.catalog_sha256,
        warehouse_path=a.warehouse, warehouse_sha256=a.warehouse_sha256,
        registry_path=a.registry, registry_sha256=a.registry_sha256,
        source_code_sha256=a.source_code_sha256, source_config_sha256=a.source_config_sha256,
        output_root=a.output_root, protected_roots=a.protected_root, sequence=a.sequence)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc).replace('_', '').isalnum() else type(exc).__name__
        print(json.dumps(dict(status='DAILY_STATUS_BLOCKED', reason=reason, trading_authority='NONE')))
        raise SystemExit(2)
