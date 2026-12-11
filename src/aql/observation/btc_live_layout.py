"""Map durable segment artifacts to their approved UTC-date scopes."""

from datetime import datetime, timezone

from aql.warehouse.storage import need

CATEGORIES = {
    '.open.json': 'manifests',
    '.clock.json': 'manifests',
    '.clock-failure.json': 'logs',
    '.transport.ndjson': 'logs',
    '.capture.ndjson': 'raw',
    '.ndjson.zst': 'raw',
    '.parquet': 'normalized',
    '.finalized.json': 'manifests',
    '.run.json': 'runs',
    '.quarantine.json': 'gaps',
    '.indicators.json': 'indicators',
    '.gaps.json': 'gaps',
    '.stop.json': 'runs',
    '.terminal.json': 'runs',
}


def paths_for(root, segment, *, utc_ns):
    """Create only the expected directories and refuse aliases."""
    from aql.observation.btc_live_segment import _safe_root

    parts = datetime.fromtimestamp(utc_ns // 1_000_000_000, timezone.utc).strftime('%Y/%m/%d').split('/')
    paths = {}
    for suffix, category in CATEGORIES.items():
        parent = root
        for piece in (category, *parts):
            parent /= piece
            parent.mkdir(exist_ok=True)
            _safe_root(parent)
        paths[suffix] = parent / (segment + suffix)
    return paths


def parse_artifact(root, path):
    pieces = path.relative_to(root).parts
    segment, delimiter, label = path.name.partition('.')
    suffix = '.' + label
    need(delimiter and suffix in CATEGORIES, 'LIVE_RESTART_UNRECOGNIZED_FILE')
    if len(pieces) != 1:
        need(len(pieces) == 5 and pieces[0] == CATEGORIES[suffix], 'LIVE_DATED_ARTIFACT_SCOPE')
        try:
            date = datetime.strptime('/'.join(pieces[1:4]), '%Y/%m/%d')
        except ValueError as error:
            raise ValueError('LIVE_DATED_ARTIFACT_SCOPE') from error
        need(date.strftime('%Y/%m/%d').split('/') == list(pieces[1:4]), 'LIVE_DATED_ARTIFACT_SCOPE')
    return segment, suffix
