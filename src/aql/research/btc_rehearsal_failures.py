"""Preserve diagnostic failure evidence alongside immutable stage artifacts."""

from datetime import datetime, timezone

from aql.research.btc_rehearsal_evidence import STAGES
from aql.research.btc_rehearsal_receipts import _read, _root, _write
from aql.warehouse.storage import canonical, seal


def now():
    return datetime.now(timezone.utc).isoformat()


def retain_failure(staging, *, stage, run_id, run_mode, started_utc, error):
    """Preserve bounded exception details and the fingerprints still readable."""
    try:
        root = _root(staging)
        available = {}
        for i in range(len(STAGES)):
            for suffix in ('log', 'output.json', 'receipt.json', 'active.json'):
                path = root / f'{i}.{suffix}'
                try:
                    available[path.name] = seal(_read(path))
                except FileNotFoundError:
                    continue
                except (ValueError, OSError):
                    available[path.name] = 'UNVERIFIED'
        failure = dict(schema='aql.rehearsal.failure.v1', integration_run_id=run_id,
                       run_mode=run_mode, stage_id=stage, started_utc=started_utc,
                       ended_utc=now(), exception_type=type(error).__name__,
                       reason=str(error)[:512] or type(error).__name__, available_evidence=available)
        _write(root / f'{STAGES.index(stage)}.failure.json', canonical(failure))
    except (OSError, ValueError):
        # A secondary output failure must not replace the original refusal.
        return


def begin_stage(staging, *, stage, run_id, run_mode, plan_pin):
    """Create a durable start marker and refuse replay of an interrupted stage."""
    import json

    from aql.warehouse.storage import need

    root = _root(staging)
    index = STAGES.index(stage)
    marker = root / f'{index}.active.json'
    started = now()
    body = dict(schema='aql.rehearsal.active-stage.v1', stage_id=stage, integration_run_id=run_id,
                run_mode=run_mode, plan_sha256=plan_pin, started_utc=started)
    try:
        _write(marker, canonical(body))
    except FileExistsError:
        prior = json.loads(_read(marker))
        need(all(prior[key] == body[key] for key in body if key != 'started_utc'),
             'REHEARSAL_ACTIVE_STAGE_PIN')
        need(not (root / f'{index}.receipt.json').exists(), 'REHEARSAL_STAGE_ALREADY_RECORDED')
        error = RuntimeError('REHEARSAL_INTERRUPTED_WITHOUT_RECEIPT')
        retain_failure(root, stage=stage, run_id=run_id, run_mode=run_mode,
                       started_utc=prior['started_utc'], error=error)
        raise error
    return started
