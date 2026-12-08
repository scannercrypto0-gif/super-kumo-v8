"""Single resumable backfill/daily catch-up runner. No scheduler or WS mutation."""
import argparse
import json
from http.client import IncompleteRead
from itertools import chain
from pathlib import Path
import time
import sqlite3

from aql.holdout import HOLDOUT_START_MS

from .engine import HistoricalWarehouse, DAY, parse_receipted_archive
from .source import VisionHTTP, archive_window, verify_nine_retained
from .symbols import DEFAULT_SYMBOL, SPOT_SYMBOLS
from .storage import canonical, need, seal
from .resume import acquire_archive, backfill_writer
from .commit import stop_if_pending


def catalog_index(warehouse):
    index = {}
    for p in warehouse.path('catalog').glob('*.json'):
        if len(p.stem) != 64:
            continue
        p = warehouse.path(f'catalog/{p.name}')
        need(p.stat().st_nlink == 1 and p.stat().st_size <= 8*1024*1024, 'CATALOG_OBJECT_BOUND')
        c = json.loads(p.read_bytes())
        if c.get('schema') != 'aql.research.warehouse-source.v1':
            continue
        need(c.get('source_zip_sha256') == p.stem and c.get('receipt_sha256') ==
             seal(canonical({k:v for k,v in c.items() if k != 'receipt_sha256'})),
             'SOURCE_CATALOG_INTEGRITY')
        index.setdefault(c['key'], []).append(c)
    return index


def admitted_gap_ranges(warehouse, index):
    gaps = []
    for records in index.values():
        for c in records:
            if c.get('source_kind') != 'OWNER_AUTHORIZED_DERIVATIVE':
                continue
            from .september_correction import verify_derivative
            raw = warehouse.path(f"raw/{c['source_zip_sha256']}.zip")
            checksum = warehouse.path(f"raw/{c['checksum_sha256']}.CHECKSUM")
            need(raw.stat().st_size <= 64*1024*1024 and checksum.stat().st_size <= 512,
                 'DERIVATION_SOURCE_BOUND')
            lineage = verify_derivative(warehouse,raw.read_bytes(),checksum.read_bytes(),
                                        c['key'],c.get('derivation'))
            gaps.extend(lineage['missing_open_time_ranges'])
    return sorted(gaps)


def period_covered(warehouse, start, end, *, inception=None, permitted_gaps=()):
    """Fast membership check; final report still verifies every bar digest.

    Only the source's proven pre-inception prefix and the exactly verified
    owner-authorized gap can be excluded from expected minute membership.
    """
    first = max(start, inception) if inception is not None else start
    for day in range(start//DAY*DAY, end, DAY):
        expected = {t for t in range(max(first,day),min(end,day+DAY),60000)
                    if not any(a <= t < b for a,b in permitted_gaps)}
        if not expected:
            continue
        path = warehouse.path(warehouse._shard_name(day))
        if not path.exists():
            return False
        con = sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)
        try:
            keys = con.execute('SELECT symbol,interval,open_ms FROM finalized_bars').fetchall()
        finally:
            con.close()
        need(len(keys) <= 1440 and all(x[:2] == (warehouse.symbol,'1m') and type(x[2]) is int
             and x[2] % 60000 == 0 and day <= x[2] < day+DAY for x in keys)
             and len({x[2] for x in keys}) == len(keys), 'SHARD_ROW_BOUND_OR_IDENTITY')
        if not expected.issubset({x[2] for x in keys}):
            return False
    return True


def retained_minutes_covered(warehouse, minutes):
    # Compare the rows that actually belonged to the archive. Gaps in its
    # source period belong to daily fallback, not repeated monthly replay.
    ranges = []
    for opened in minutes:
        if ranges and ranges[-1][1] == opened:
            ranges[-1][1] = opened + 60000
        else:
            ranges.append([opened, opened + 60000])
    return all(period_covered(warehouse, start, end) for start, end in ranges)


def run(warehouse, source, *, now_ms, archive_limit=12, daily_only=False, recheck_publisher=False, progress=None, clock_ms=None, continue_on_source_error=False, source_plan=None, recheck_rejected=False, trial=False, admission_check=None, document_gaps=False, gap_phase='backfill', nine_obstacles=None):
    need(getattr(source, 'symbol', DEFAULT_SYMBOL) == warehouse.symbol,
         'WAREHOUSE_SOURCE_SYMBOL_MISMATCH')
    need(nine_obstacles is None or document_gaps, 'NINE_OBSTACLE_SCOPE')
    if continue_on_source_error:
        need(admission_check is None and not document_gaps, 'ADMISSION_CHECK_REQUIRES_STRICT_RUNNER')
        from .resilient import run as resilient_run
        return resilient_run(warehouse, source, now_ms=now_ms, archive_limit=archive_limit,
            daily_only=daily_only, recheck_publisher=recheck_publisher,
            progress=progress, clock_ms=clock_ms, source_plan=source_plan, recheck_rejected=recheck_rejected, trial=trial)
    need(source_plan is None, 'EXACT_PLAN_REQUIRES_RESILIENT_RUNNER')
    need(type(archive_limit) is int and 1 <= archive_limit <= 10000, 'ARCHIVE_RUN_BOUND')
    need(not document_gaps or (warehouse.symbol != DEFAULT_SYMBOL and admission_check is not None),
         'GAP_ACQUISITION_SCOPE')
    if nine_obstacles is not None:
        from .nine_obstacles import transport
        from .resilient import retry
    from . import native_anomaly
    allow_native_anomaly = isinstance(source, VisionHTTP)
    anomaly_catalog = native_anomaly.catalog() if allow_native_anomaly else {}
    with backfill_writer(warehouse, catalog_index, trial=trial,
                         admission_check=admission_check,
                         adopt_legacy_eth=document_gaps and gap_phase == 'trial') as (checkpoint, index):
        if document_gaps:
            from .gap_registry import checkpoint_discovery, lock_contract, record_discovery_failure
            if nine_obstacles is not None:
                nine_obstacles.resume(warehouse)
            lock_contract(warehouse)
        try:
            discovery_ms = min(now_ms, HOLDOUT_START_MS) if allow_native_anomaly else now_ms
            if nine_obstacles is None:
                listing = source.discover(now_ms=discovery_ms)
            else:
                nine_obstacles.context(warehouse, None, 'DISCOVERY')
                listing, _ = retry(lambda: source.discover(now_ms=discovery_ms),
                                   event=lambda _: None, sleep=nine_obstacles.sleep)
        except (ValueError, OSError) as exc:
            if document_gaps and nine_obstacles is None:
                record_discovery_failure(warehouse, gap_phase, exc)
            raise
        for item in listing:
            start, end = archive_window(item['key'], symbol=warehouse.symbol)
            if allow_native_anomaly:
                need((item['start_ms'], item['end_ms']) == (start, end), 'NATIVE_ANOMALY_ARCHIVE_IDENTITY')
                need(end <= discovery_ms, 'NATIVE_ANOMALY_HOLDOUT')
        snapshot = dict(schema='aql.warehouse.source-listing.v1', observed_ms=now_ms,
                        archives=listing, authority=source.authority,
                        source_class='RETROSPECTIVE_NON_PIT')
        listing_evidence = getattr(source, 'listing_evidence', None)
        if document_gaps and listing_evidence is not None:
            snapshot.update(listing_evidence)
        listing_pin = warehouse.document('catalog', snapshot).stem
        if document_gaps:
            if nine_obstacles is not None:
                nine_obstacles.check_listing({item['key'] for item in listing})
            checkpoint_discovery(warehouse, gap_phase, listing_pin)
        if progress: progress(dict(event='SOURCE_LISTING_READY',archive_objects=len(listing),
            first_period_ms=min(r['start_ms'] for r in listing),
            latest_complete_period_end_ms=max(r['end_ms'] for r in listing)))
        monthly = [r for r in listing if '/monthly/' in r['key']]
        latest_month = max((r['end_ms'] for r in monthly), default=0)
        daily = [r for r in listing if '/daily/' in r['key']]
        allowed_gaps = [] if document_gaps else admitted_gap_ranges(warehouse,index)
        admitted = [c for records in index.values() for c in records]
        inception = min((c['first_open_ms'] for c in admitted),default=None)
        # Monthly first. Daily candidates fill only genuine remaining coverage;
        # known source boundaries and the authorized gap are never fabricated.
        candidates = [] if daily_only else list(monthly)
        anomaly_months = {*anomaly_catalog, *native_anomaly.detected_keys(warehouse)}
        for row in daily:
            if allow_native_anomaly and native_anomaly.monthly_substitution(
                    row, anomaly_months, warehouse.symbol):
                continue
            if (document_gaps or allow_native_anomaly and not daily_only) and any(m['start_ms'] <= row['start_ms'] and row['end_ms'] <= m['end_ms']
                                     for m in monthly):
                continue  # A monthly partition is not backfilled from duplicate daily listings.
            if document_gaps or row['start_ms'] >= latest_month or not period_covered(warehouse,
                    row['start_ms'],row['end_ms'],inception=inception,permitted_gaps=allowed_gaps):
                candidates.append(row)
        results, failures = [], []
        examined = 0
        last_imported_at = now_ms
        deferred, revisit, attempts = {}, [], {}
        for item in chain(candidates, revisit):
            key = item['key']
            revisiting = key in deferred
            # Monthly ingestion earlier in this run may already cover a daily
            # candidate. Recheck now to avoid downloading duplicate originals.
            if (not document_gaps and '/daily/' in item['key'] and not recheck_publisher
                    and period_covered(warehouse,item['start_ms'],item['end_ms'],
                                       inception=inception,permitted_gaps=allowed_gaps)):
                continue
            if examined >= archive_limit and not revisiting:
                if nine_obstacles is None:
                    break
                continue
            # Completed keys are verified against retained bytes. Revisions
            # are detected by subsequent checksum fetch, never overwritten.
            receipts = index.get(item['key'], [])
            if nine_obstacles is not None:
                nine_obstacles.context(warehouse, key, 'RETAINED')
                for receipt in receipts:
                    verify_nine_retained(warehouse, receipt['source_zip_sha256'],
                                         receipt['checksum_sha256'], required=True)
            saved_anomaly = native_anomaly.retained(warehouse, item['key']) if allow_native_anomaly else None
            if saved_anomaly is not None and recheck_publisher:
                pin = source.publisher_pin(item['key'])
                need(pin == seal(saved_anomaly[0]) and source.checksums[item['key']] == saved_anomaly[1], 'NATIVE_ANOMALY_REDERIVATION_MISMATCH')
            if saved_anomaly is not None:
                raw, checksum, detected_at = saved_anomaly
                results.append(native_anomaly.process(warehouse, raw, checksum, item['key'], detected_at))
                index = catalog_index(warehouse)
                checkpoint.refresh(index)
                if nine_obstacles is not None:
                    nine_obstacles.close(warehouse, item, listing_pin, None, 0)
                continue
            if receipts and not recheck_publisher and item['key'] not in anomaly_catalog:
                c = receipts[0]
                raw = warehouse.path(f"raw/{c['source_zip_sha256']}.zip").read_bytes()
                checksum = warehouse.path(f"raw/{c['checksum_sha256']}.CHECKSUM").read_bytes()
                need(seal(raw) == c['source_zip_sha256'] and seal(checksum) == c['checksum_sha256'],
                     'RETAINED_RAW_CORRUPT')
                rows, _ = parse_receipted_archive(warehouse, raw, checksum, c)
                if retained_minutes_covered(warehouse, (row['open_ms'] for row in rows)):
                    if nine_obstacles is not None:
                        nine_obstacles.close(warehouse, item, listing_pin, None, 0)
                    continue
                # Reconcile only missing committed rows from the verified original.
                result = warehouse.import_archive(raw, checksum, item['key'],
                                                   observed_ms=c['observed_ms'],
                                                   derivation=c.get('derivation'))
                results.append(result)
                if progress: progress(dict(event='RETAINED_ARCHIVE_RECONCILED',**result))
                continue
            examined += not revisiting
            path = None
            stage = 'ACQUIRE'
            if nine_obstacles is not None:
                nine_obstacles.context(warehouse, key, stage)
                admission_check(warehouse)

            def acquire():
                attempts[key] = attempts.get(key, 0) + 1
                return acquire_archive(source, warehouse, item,
                                       nine_index=index if nine_obstacles is not None else None)

            try:
                if nine_obstacles is None:
                    path, checksum = acquire_archive(source, warehouse, item)
                else:
                    (path, checksum), _ = retry(acquire, event=lambda _: None,
                                               key=key, sleep=nine_obstacles.sleep)
                stage = 'INGEST'
                if nine_obstacles is not None:
                    nine_obstacles.context(warehouse, key, stage)
                    admission_check(warehouse)
                imported_at = clock_ms() if clock_ms else now_ms
                need(type(imported_at) is int and imported_at >= last_imported_at,
                     'BACKFILL_CLOCK_REGRESSION')
                if nine_obstacles is not None:
                    last_imported_at = imported_at
                raw = path.read_bytes()
                if allow_native_anomaly:
                    anomaly = native_anomaly.process(warehouse, raw, checksum, item['key'], imported_at)
                    if anomaly is not None:
                        results.append(anomaly)
                        index = catalog_index(warehouse)
                        checkpoint.refresh(index)
                        if nine_obstacles is not None:
                            nine_obstacles.close(warehouse, item, listing_pin, deferred.pop(key, None), attempts[key])
                        continue
                derivation = None
                if document_gaps and not allow_native_anomaly:
                    from .september_correction import ETH_KEY, ETH_ZIP_PIN, prepare_eth_archive
                    if item['key'] == ETH_KEY and seal(raw) == ETH_ZIP_PIN:
                        raw, checksum, derivation = prepare_eth_archive(warehouse, raw, checksum)
                result = warehouse.import_archive(raw, checksum, item['key'],
                                                  observed_ms=imported_at, derivation=derivation)
                results.append(result)
                record = json.loads(warehouse.path(f"catalog/{result['source_sha256']}.json").read_bytes())
                index.setdefault(item['key'],[]).append(record)
                checkpoint.refresh(index)
                inception = min(inception,record['first_open_ms']) if inception is not None else record['first_open_ms']
                if nine_obstacles is not None:
                    nine_obstacles.close(warehouse, item, listing_pin, deferred.pop(key, None), attempts[key])
                if progress: progress(dict(event='ARCHIVE_IMPORTED',**result))
            except (ValueError, OSError, IncompleteRead) as exc:
                if isinstance(exc, IncompleteRead) and nine_obstacles is None:
                    raise
                stop_if_pending(warehouse, exc)
                if nine_obstacles is not None and stage == 'ACQUIRE' and transport(exc):
                    deferred[key] = nine_obstacles.defer(warehouse, item, listing_pin, exc, attempts[key],
                                                        deferred.get(key))
                    if not revisiting:
                        revisit.append(item)
                    continue
                if nine_obstacles is not None and str(exc) not in {
                        'PUBLISHER_CHECKSUM_MISMATCH', 'NATIVE_TIME_OR_MARKET_FIELDS'}:
                    raise
                failure = dict(key=item['key'], error_type=type(exc).__name__, reason=str(exc))
                if path is not None and str(exc) == 'NATIVE_TIME_OR_MARKET_FIELDS':
                    from .diagnose import diagnose_archive
                    failure['native_diagnostic'] = diagnose_archive(path.read_bytes(),checksum,
                        item['key'], observed_ms=now_ms, symbol=warehouse.symbol)
                warehouse.document('quarantine', failure)
                failures.append(failure)
                if nine_obstacles is not None:
                    raise
                # Stop on storage, conflict or integrity errors, preserve partial
                # download for retry. Never silently skip to a success claim.
                break
        if nine_obstacles is not None:
            nine_obstacles.context(warehouse, None, 'VERIFY')
        if progress: progress(dict(event='VERIFYING_FINAL_STORED_COVERAGE'))
        if admission_check is not None:
            admission_check(warehouse)
        report = warehouse.report()
        source_end = max(r['end_ms'] for r in listing)
        first_key = min(listing, key=lambda r: (r['start_ms'], -r['end_ms']))['key']
        first_records = []
        for pth in warehouse.path('catalog').glob('*.json'):
            record = json.loads(pth.read_bytes())
            if record.get('schema') == 'aql.research.warehouse-source.v1' and record['key'] == first_key:
                first_records.append(record)
        full = bool(first_records and not failures and report['one_minute_rows']
                    and not report['internal_gaps']
                    and report['stored_last_open_ms'] + 60000 == source_end
                    and report['stored_first_open_ms'] == min(r['first_open_ms'] for r in first_records))
        anomalies = native_anomaly.records(warehouse)
        if anomalies:
            physical_gaps = report['internal_gaps']
            report['physical_gaps'] = physical_gaps
            report['internal_gaps'] = native_anomaly.missing_ranges(physical_gaps, anomalies)
        admitted_keys = set(index) | {entry['key'] for entry in anomalies}
        research_blocked = any(entry['disposition'] == 'NEW_ANOMALY' or entry['incidents']
                               for entry in anomalies)
        if anomalies:
            full = False
        required_keys = {r['key'] for r in monthly} if not daily_only else set()
        # Daily partitions are required wherever no monthly partition exists.
        for row in daily:
            if not any(m['start_ms'] <= row['start_ms'] and row['end_ms'] <= m['end_ms'] for m in monthly):
                required_keys.add(row['key'])
        for item in candidates:
            if item['key'] not in admitted_keys and not period_covered(warehouse,
                    item['start_ms'],item['end_ms'],inception=inception,permitted_gaps=allowed_gaps):
                required_keys.add(item['key'])
        pending = sorted(required_keys-admitted_keys)
        if nine_obstacles is not None:
            need(set(nine_obstacles.previous) <= set(deferred), 'NINE_OBSTACLE_REVISIT_INCOMPLETE')
        if deferred:
            need(set(deferred) <= set(pending), 'NINE_DEFERRED_PARTITION_NOT_PENDING')
            report['source_obstacles'] = deferred
        exhausted = not failures and not pending
        source_tail_reached = bool(report['stored_last_open_ms'] is not None and
                                   report['stored_last_open_ms']+60000 == source_end)
        report.update(acquisition_plan_exhausted=exhausted, pending_source_partitions=pending,
                      latest_published_close_reached=source_tail_reached,
                      permitted_missing_ranges=allowed_gaps,
                      internal_missing_minutes=sum((b-a)//60000 for a,b in report['internal_gaps']),
                      source_listing_first_ms=min(r['start_ms'] for r in listing),
                      source_listing_last_complete_end_ms=max(r['end_ms'] for r in listing),
                      latest_source_daily_end_ms=max((r['end_ms'] for r in daily), default=None),
                      listing_snapshot_sha256=listing_pin,
                      this_run=results, failures=failures,
                      status=('RUN_BLOCKED' if failures else
                              'DOCUMENTED_ANOMALIES_RESEARCH_BLOCKED' if research_blocked else
                              'PASS_WITH_DOCUMENTED_ANOMALIES' if anomalies else 'BOUNDED_RUN_FINISHED'),
                      full_history_verified=full,
                      history_scope='FIRST_ROW_OF_EARLIEST_LISTED_ARCHIVE_TO_LAST_PUBLISHED_CLOSED_PERIOD',
                      daily_scheduler='NOT_MODIFIED_BY_RUNNER')
        if document_gaps:
            if listing_evidence is not None:
                report.update(listing_evidence)
            report['gap_phase'] = gap_phase
            from .gap_registry import publish
            report['gap_registry_sha256'] = publish(warehouse, report, complete=exhausted)
        warehouse.document('receipts', report)
        return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=('backfill', 'daily', 'report'))
    p.add_argument('--root', type=Path, default=Path('E:/ATLAS/DataWarehouse'))
    p.add_argument('--symbol', choices=sorted(SPOT_SYMBOLS), default=DEFAULT_SYMBOL)
    p.add_argument('--authorization', type=Path)
    p.add_argument('--recheck-publisher', action='store_true')
    p.add_argument('--archive-limit', type=int, default=12)
    p.add_argument('--trial', action='store_true', help='resume an existing root only with valid backfill progress')
    a = p.parse_args()
    if a.trial and a.mode != 'backfill':
        p.error('--trial requires backfill')
    warehouse = HistoricalWarehouse(a.root, symbol=a.symbol)
    if a.mode == 'report':
        result = warehouse.report()
    else:
        need(a.authorization is not None, 'SOURCE_AUTHORIZATION_REQUIRED')
        source = VisionHTTP(authority=json.loads(a.authorization.read_bytes()), symbol=warehouse.symbol)
        result = run(warehouse, source, now_ms=time.time_ns() // 1_000_000,
                     archive_limit=a.archive_limit, daily_only=a.mode == 'daily',
                     recheck_publisher=a.recheck_publisher, trial=a.trial, clock_ms=lambda:time.time_ns()//1000000)
    print(json.dumps(result, sort_keys=True, indent=2))
    if result.get('failures') or (a.mode == 'backfill' and result.get('internal_gaps')):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
