"""Synthetic, offline tests for the Warehouse package import boundary."""
import ast
import hashlib
import inspect
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse import authority, quarantine
from aql.warehouse.storage import canonical, seal
from tests.test_september_correction import eth_source, generated_source, legacy_eth_rejection


ROOT = Path(__file__).resolve().parents[1]
MODULES = ('runner', 'resilient', 'gap_census', 'research_inventory',
           'resume', 'native_anomaly', 'gap_registry')
LISTING_PIN = '53ff32602aaa38cd27bdef27a735f590f317e3dff4de82e3fdba0b95fbd6f401'


def test_relocated_bodies_match_accepted_baseline():
    # Exact source fingerprints from e90c1d2:tools/warehouse_nine.py.
    expected = {
        'recognized_eth_rejection': 'de19197d1b3cbce7d9d3474ab34a6c8fc027404575abbc6b99110f3cee21e2cc',
        'quarantine_census': 'd4cbf10ac3088e878117abd466fd48dcc32ef4a33c294120c92cb0e0ccbf5059',
    }
    for name, pin in expected.items():
        source = inspect.getsource(getattr(quarantine, name)).rstrip()
        if name == 'recognized_eth_rejection':
            december = ("    from .native_anomaly import ETH_DECEMBER_KEY\n"
                        "    if row.get('key') == ETH_DECEMBER_KEY:\n"
                        "        return _recognized_eth_december(warehouse=store, row=row)\n\n")
            assert source.count(december) == 1
            source = source.replace(december, '', 1)
        assert hashlib.sha256(source.encode()).hexdigest() == pin


def test_legacy_holdout_loads_without_aql_and_matches_authoritative_value(tmp_path):
    legacy = ROOT / 'tools/atlas_holdout.py'
    tree = ast.parse(legacy.read_text(encoding='utf-8'))
    assert len(tree.body) == 2 and ast.get_docstring(tree)
    assignment = tree.body[1]
    assert isinstance(assignment, ast.Assign)
    assert [target.id for target in assignment.targets] == ['HOLDOUT_START_MS']
    assert ast.literal_eval(assignment.value) == HOLDOUT_START_MS == 1795392000000

    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c',
         "import runpy, sys; "
         "print(runpy.run_path(sys.argv[1])['HOLDOUT_START_MS']); "
         "assert not any(name == 'aql' or name.startswith('aql.') for name in sys.modules)",
         str(legacy)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert int(result.stdout) == HOLDOUT_START_MS


def test_legacy_exports_and_exact_authority():
    from tools import warehouse_nine
    assert warehouse_nine.LISTING_AUTHORITY == authority.LISTING_AUTHORITY
    assert canonical(warehouse_nine.LISTING_AUTHORITY) == canonical(authority.LISTING_AUTHORITY)
    assert seal(canonical(authority.LISTING_AUTHORITY)) == LISTING_PIN
    for name in ('quarantine_census', 'recognized_eth_rejection'):
        assert getattr(warehouse_nine, name) is getattr(quarantine, name)


def test_warehouse_source_guard():
    root = ROOT / 'src/aql/warehouse'
    for path in root.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                assert node.module.split('.')[0] != 'tools', path
            if isinstance(node, ast.Import):
                assert all(alias.name.split('.')[0] != 'tools' for alias in node.names), path
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                assert node.id != 'HOLDOUT_START_MS', path
    for module in MODULES:
        tree = ast.parse((root / f'{module}.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module == 'aql.holdout']
        assert len(imports) == (2 if module == 'resume' else 1), module
        assert all(any(alias.name == 'HOLDOUT_START_MS' for alias in node.names)
                   for node in imports), module


@pytest.mark.parametrize(('case', 'counts'), [
    ('empty', (0, 0, 0, 0)),
    ('transport', (1, 1, 0, 0)),
    ('documented', (1, 0, 1, 0)),
    ('unknown', (1, 0, 0, 1)),
    ('wrong_zip', (1, 0, 0, 1)),
    ('wrong_checksum', (1, 0, 0, 1)),
    ('altered_diagnostic', (1, 0, 0, 1)),
    ('other_symbol', (1, 0, 0, 1)),
    ('digest', None),
    ('json', None),
    ('bound', None),
    ('altered_retained_bytes', None),
])
def test_census_baseline_outcomes(tmp_path, eth_source, case, counts):
    from tools import warehouse_nine

    store = SimpleNamespace(path=lambda name: tmp_path / name,
                            symbol='BTCUSDT' if case == 'other_symbol' else 'ETHUSDT')
    directory = store.path('quarantine')
    directory.mkdir()
    original, checksum, _ = eth_source
    store.path('raw').mkdir()
    store.path(f'raw/{seal(original)}.zip').write_bytes(
        original + b'changed' if case == 'altered_retained_bytes' else original)
    store.path(f'raw/{seal(checksum)}.CHECKSUM').write_bytes(checksum)

    row = legacy_eth_rejection()
    if case == 'wrong_zip':
        row['source_sha256'] = '0' * 64
    elif case == 'wrong_checksum':
        row['checksum_sha256'] = '0' * 64
    elif case == 'altered_diagnostic':
        row['native_diagnostic'] = {}
    elif case == 'transport':
        row = {'reason': 'DOWNLOAD_INTERRUPTED'}
    elif case == 'unknown':
        row = {'reason': 'UNRECOGNIZED'}
    raw = canonical(row)
    if case == 'json':
        raw = b'{'
    elif case == 'bound':
        raw = b' ' * (8 * 1024 * 1024 + 1)
    if case != 'empty':
        pin = '0' * 64 if case == 'digest' else seal(raw)
        (directory / f'{pin}.json').write_bytes(raw)

    if counts is not None:
        expected = dict(zip(('quarantine_records', 'transport_interruptions',
                             'documented_eth_anomaly_records', 'integrity_quarantine_records'),
                            counts, strict=True))
        assert quarantine.quarantine_census(store) == warehouse_nine.quarantine_census(store) == expected
        if case != 'empty':
            assert quarantine.recognized_eth_rejection(store, row) is (case == 'documented')
    else:
        error = {
            'digest': (ValueError, 'NINE_QUARANTINE_DIGEST'),
            'json': (json.JSONDecodeError, 'Expecting property name'),
            'bound': (ValueError, 'NINE_QUARANTINE_BOUND'),
            'altered_retained_bytes': (ValueError, 'ORIGINAL_PIN_MISMATCH'),
        }[case]
        with pytest.raises(error[0], match=error[1]):
            quarantine.quarantine_census(store)
        if case == 'altered_retained_bytes':
            with pytest.raises(ValueError, match='ORIGINAL_PIN_MISMATCH'):
                quarantine.recognized_eth_rejection(store, row)


def test_isolated_warehouse_graph_and_runtime_paths(tmp_path):
    script = """
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace

root, fixture = map(Path, sys.argv[1:])
assert sys.flags.isolated and sys.flags.dont_write_bytecode
assert all(Path(path).resolve() not in (root, root / 'tools') for path in sys.path)
sys.path.insert(0, str(root / 'src'))
from aql.holdout import HOLDOUT_START_MS
from aql.warehouse import authority, gap_census, gap_registry, quarantine, resume
from aql.warehouse.commit import state_bytes
from aql.warehouse.source import LIST_HOST, archive_window
from aql.warehouse.storage import canonical, seal

for name in 'runner resilient gap_census research_inventory resume native_anomaly gap_registry'.split():
    module = importlib.import_module(f'aql.warehouse.{name}')
    assert Path(module.__file__).resolve() == root / 'src/aql/warehouse' / f'{name}.py'

assert HOLDOUT_START_MS == 1795392000000
gap_census.request_window(HOLDOUT_START_MS - 60000, HOLDOUT_START_MS)
try:
    gap_census.request_window(HOLDOUT_START_MS - 60000, HOLDOUT_START_MS + 60000)
except ValueError as error:
    assert str(error) == 'GAP_REGISTRY_HOLDOUT_OR_WINDOW'
else:
    raise AssertionError('past-cutoff window accepted')

s = SimpleNamespace(symbol='ETHUSDT', root=fixture, path=lambda name: fixture / name,
                    cap=42, reserve=0, _owned_paths=lambda: fixture.rglob('*'))
for name in resume.LAYOUT:
    s.path(name).mkdir()
s.path('catalog/warehouse-policy.json').write_bytes(canonical(dict(
    schema='aql.warehouse.policy.v1', root=str(s.root), cap=s.cap, reserve=s.reserve)))
s.path('catalog/writer.lock').touch()

# First local import site, using the actual helper with no legacy docs.
assert resume._pinned_legacy_eth_documents(s, {}, {}, []) == set()

# Second local import site and actual census inside adoption. The synthetic
# bad digest makes the census reject before any registry recovery or write.
key = 'data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2017-08.zip'
assert quarantine.quarantine_census(s)['integrity_quarantine_records'] == 0
record = s.path('quarantine/' + '0' * 64 + '.json')
record.write_bytes(b'{}')
before = {p: p.read_bytes() for p in fixture.rglob('*') if p.is_file()}
try:
    resume.verified_legacy_eth_index(s, lambda store: {key: [{}]}, fixture / 'marker')
except ValueError as error:
    assert str(error) == 'NINE_QUARANTINE_DIGEST'
else:
    raise AssertionError('invalid quarantine digest accepted')
assert {p: p.read_bytes() for p in fixture.rglob('*') if p.is_file()} == before

# The actual acquisition validator must enter the listing custody path.
start, end = archive_window(key, symbol=s.symbol)
listing_authority = seal(canonical(authority.LISTING_AUTHORITY))
def document(section, body):
    raw = canonical(body)
    pin = seal(raw)
    s.path(f'{section}/{pin}.json').write_bytes(raw)
    return pin

listing = document('catalog', dict(schema='aql.warehouse.source-listing.v1',
    authority={}, observed_ms=end, listing_source=LIST_HOST,
    listing_authority_sha256=listing_authority,
    archives=[dict(key=key, start_ms=start, end_ms=end)]))
s.path(gap_registry.discovery_path('trial')).write_bytes(state_bytes(dict(
    symbol=s.symbol, phase='trial', listing_sha256=listing)))
evidence = dict(schema='aql.warehouse.gap-acquisition.v1', symbol=s.symbol,
    phase='trial', listing_sha256=listing, listing_authority_sha256=listing_authority,
    failure_sha256s=[], discovery_failure_sha256=None, receipt_sha256s=[],
    pending_source_partitions=[key], acquisition_plan_exhausted=False)
assert gap_registry.acquisition(s, document('receipts', evidence), [])[
    'listing_authority_sha256'] == listing_authority
evidence['listing_authority_sha256'] = '0' * 64
try:
    gap_registry.acquisition(s, document('receipts', evidence), [])
except ValueError as error:
    assert str(error) == 'GAP_REGISTRY_LISTING_AUTHORITY'
else:
    raise AssertionError('wrong listing authority accepted')

assert not any(name == 'tools' or name.startswith('tools.') for name in sys.modules)
print('isolated modules, both resume sites, quarantine census, listing custody, Holdout boundary: PASS')
"""
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c', script, str(ROOT), str(tmp_path)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith('Holdout boundary: PASS\n')
