"""Optional bounded publication; native custody checks stay with caller."""

def start():
    try:
        from aql.optional_report import OptionalReportIsolation
        return OptionalReportIsolation()
    except Exception:
        return None


def submit(worker, **kwargs):
    if worker is None:
        return dict(status='DEGRADED', reason='OPTIONAL_PUBLISHER_UNAVAILABLE')
    try:
        # Serialize paths in memory only. The child alone touches report files.
        from pathlib import Path
        def plain(value):
            if isinstance(value, Path): return str(value)
            if isinstance(value, dict): return {k:plain(v) for k,v in value.items()}
            if isinstance(value, (list,tuple)): return [plain(v) for v in value]
            return value
        accepted = worker.submit('warehouse', plain(kwargs))
        return dict(worker.health, submitted=accepted)
    except Exception:
        return dict(status='DEGRADED', reason='OPTIONAL_PUBLICATION_FAILED')


def finish(worker):
    if worker is None: return dict(status='DEGRADED', reason='OPTIONAL_PUBLISHER_UNAVAILABLE')
    try:
        worker.close()
        return worker.health
    except Exception:
        return dict(status='DEGRADED', reason='OPTIONAL_PUBLICATION_FAILED')
