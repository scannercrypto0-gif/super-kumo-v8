import json
import shutil
import subprocess

import pytest

from tests.test_warehouse import DAY, KEY, fixture, warehouse
from tools import atlas_preflight as preflight
from tools import warehouse_nine as nine
from tools.merge_readiness import run_acceptance as acceptance


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, 'add', '.')
    git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-m', 'fixture')
    return git(repo, 'rev-parse', 'HEAD')


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    repo = tmp_path / 'checkout'
    repo.mkdir()
    git(repo, 'init')
    for directory in ('src', 'tools'):
        shutil.copytree(preflight.REPO / directory, repo / directory,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # Build V1 from the immutable evidence, even on shallow offline CI.
    source = preflight.REPO
    entries = acceptance.load_v1_map(source)
    carrier = json.loads((source / acceptance.MIGRATION).read_bytes())['historical_carrier']
    historical = acceptance.verify_v1_carrier(source, entries, carrier)
    for name, raw in {**historical, acceptance.CORE_MAP:
                      (source / acceptance.CORE_MAP).read_bytes()}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    (repo / '.gitignore').write_text('ignored.bin\n')
    head = commit(repo)
    monkeypatch.setattr(preflight, 'disk', lambda _: ('PASS', 'synthetic reserve'))
    return repo, head


def test_fred_bootstraps_without_macro_or_collector(tmp_path, checkout, capsys):
    repo, head = checkout
    before = list(tmp_path.iterdir())
    assert preflight.run(tmp_path, steps=['fred'], expected_head=head, repo=repo) == 0
    lines = capsys.readouterr().out
    assert 'PASS FRED destination: MacroStore will be created' in lines
    assert 'collector evidence' not in lines
    assert list(tmp_path.iterdir()) == before
    (tmp_path / 'MacroStore').mkdir()
    assert preflight.run(tmp_path, steps=['fred'], expected_head=head, repo=repo) == 0


def test_trial_preflight_verifies_authority_without_collector_or_macro(tmp_path, checkout,
                                                                monkeypatch, capsys):
    repo, head = checkout
    store = warehouse(tmp_path / 'DataWarehouse')
    with store.writer():
        pass
    authority = tmp_path / 'private' / 'warehouse-gap-authority.json'
    authority.parent.mkdir()

    def prerequisites(atlas, mode, *, symbols):
        return nine.check_prerequisites(atlas, mode, symbols=symbols, factory=warehouse,
                                        free_space=lambda _: 2 * nine.RESERVE_BYTES)

    monkeypatch.setattr(preflight, 'check_prerequisites', prerequisites)
    assert preflight.run(tmp_path, steps=['trial'], expected_head=head, repo=repo) == 2
    assert 'NINE_AUTHORITY_FILE_REQUIRED' in capsys.readouterr().out
    authority.write_text(json.dumps(nine.AUTHORITY))
    assert preflight.run(tmp_path, steps=['trial'], expected_head=head, repo=repo) == 0
    assert 'PASS ETH trial:' in capsys.readouterr().out
    assert not (tmp_path / 'MacroStore').exists()
    assert not (tmp_path / 'reports').exists()


def test_btc_requires_verified_collector_and_native_window(tmp_path, checkout, monkeypatch, capsys):
    from tests.test_atlas_daily_health_evidence import DailyHealthEvidenceTests

    repo, head = checkout
    start = preflight.START
    key = KEY.replace('2024-01-01', '2023-04-01')
    store = warehouse(tmp_path / 'DataWarehouse')
    monkeypatch.setattr(preflight, 'HistoricalWarehouse', warehouse)
    monkeypatch.setattr(preflight, 'END', start + DAY)
    monkeypatch.setenv('COMPUTERNAME', 'TESTHOST')
    kwargs = dict(steps=['backtest'], expected_head=head, repo=repo)

    assert preflight.run(tmp_path, **kwargs) == 2
    assert 'UNKNOWN collector evidence:' in capsys.readouterr().out
    evidence = DailyHealthEvidenceTests().evidence_tree(tmp_path)
    assert preflight.run(tmp_path, collector=evidence, **kwargs) == 2
    assert 'FAIL warehouse:' in capsys.readouterr().out

    raw, manifest = fixture(start, key)
    with store.writer():
        store.import_archive(raw, manifest, key, observed_ms=start + DAY)
    assert preflight.run(tmp_path, collector=evidence, **kwargs) == 0
    output = capsys.readouterr().out
    assert 'PASS collector evidence:' in output
    assert 'PASS warehouse: 1440' in output
    from aql.warehouse.commit import INTENT
    store.path(INTENT).write_bytes(b'fixture pending marker')
    assert preflight.run(tmp_path, collector=evidence, **kwargs) == 2
    assert 'COMMIT_PENDING' in capsys.readouterr().out


def test_checkout_pin_and_cleanliness(tmp_path):
    git(tmp_path, 'init')
    tracked = tmp_path / 'tracked'
    tracked.write_text('fixture\n')
    (tmp_path / '.gitignore').write_text('ignore.me\n')
    head = commit(tmp_path)
    assert preflight.local_checkout(tmp_path, head)[0] == 'PASS'
    with pytest.raises(ValueError, match='CHECKOUT_HEAD_MISMATCH'):
        preflight.local_checkout(tmp_path, '1' * 40)
    for path in (tracked, tmp_path / 'untracked', tmp_path / 'ignore.me'):
        path.write_text('modified\n')
        with pytest.raises(ValueError, match='CHECKOUT_DIRTY'):
            preflight.local_checkout(tmp_path, head)
        if path == tracked:
            git(tmp_path, 'restore', '--', path.name)
        else:
            path.unlink()
    git(tmp_path, 'update-index', '--assume-unchanged', tracked.name)
    with pytest.raises(ValueError, match='CHECKOUT_INDEX_FLAGS'):
        preflight.local_checkout(tmp_path, head)


def test_missing_atlas_stops_without_touching_files(tmp_path):
    assert preflight.run(tmp_path / 'absent', steps=['fred'], expected_head='') == 2
    assert not list(tmp_path.iterdir())


def test_preflight_refuses_v2_even_at_exact_clean_head(tmp_path, checkout, capsys):
    repo, base = checkout
    record = repo / acceptance.MIGRATION
    record.write_bytes((preflight.REPO / acceptance.MIGRATION).read_bytes())
    head = commit(repo)
    assert preflight.run(tmp_path, steps=['fred'], expected_head=head, repo=repo) == 2
    assert 'ACCEPTED_CORE_V2_OPERATIONAL_RELEASE_UNAVAILABLE' in capsys.readouterr().out

    claim = json.loads(record.read_bytes())
    claim.update(approval='APPROVED', checks='SUCCESS', merge_identity=head)
    record.write_text(json.dumps(claim), encoding='utf-8')
    head = commit(repo)
    assert preflight.run(tmp_path, steps=['fred'], expected_head=head, repo=repo) == 2
    assert 'ACCEPTED_CORE_V2_OPERATIONAL_RELEASE_UNAVAILABLE' in capsys.readouterr().out

    git(repo, 'checkout', '--detach', base)
    git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'merge', '--no-ff', '-m', 'Fixture merge', head)
    merge = git(repo, 'rev-parse', 'HEAD')
    assert git(repo, 'show', '-s', '--format=%P', merge).split() == [base, head]
    assert preflight.run(tmp_path, steps=['fred'], expected_head=merge, repo=repo) == 2
    assert 'ACCEPTED_CORE_V2_OPERATIONAL_RELEASE_UNAVAILABLE' in capsys.readouterr().out


def test_preflight_refuses_modified_v1_map(tmp_path, checkout, capsys):
    repo, _ = checkout
    path = repo / acceptance.CORE_MAP
    path.write_bytes(path.read_bytes() + b' ')
    head = commit(repo)
    assert preflight.run(tmp_path, steps=['fred'], expected_head=head, repo=repo) == 2
    assert 'ACCEPTED_CORE_SOURCE_PIN_MISMATCH' in capsys.readouterr().out


@pytest.mark.parametrize('variant', ['missing', 'extra', 'changed'])
def test_v1_carrier_checks_offline_membership_and_bytes(tmp_path, variant):
    git(tmp_path, 'init')
    entries = acceptance.load_v1_map(preflight.REPO)
    carrier = json.loads((preflight.REPO / acceptance.MIGRATION).read_bytes())['historical_carrier']
    path = acceptance.WORKFLOW
    oid = next(entry['git_blob'] for entry in entries if entry['path'] == path)
    missing = subprocess.run(['git', '-C', str(tmp_path), 'cat-file', '-e', oid],
                             capture_output=True)
    assert missing.returncode != 0
    evidence = acceptance.verify_v1_carrier(tmp_path, entries, carrier)
    assert acceptance.sha256(evidence[path]) == acceptance.OLD_WORKFLOW_SHA

    if variant == 'missing':
        del carrier[path]
    elif variant == 'extra':
        carrier['extra'] = carrier[path]
    else:
        carrier[path]['size'] += 1
    with pytest.raises(ValueError, match='ACCEPTED_CORE_CARRIER_'):
        acceptance.verify_v1_carrier(tmp_path, entries, carrier)
