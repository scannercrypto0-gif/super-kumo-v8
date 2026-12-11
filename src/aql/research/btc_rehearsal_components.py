"""Verify the specific reviewed code artifacts loaded for Cycle 3 stages."""

import importlib
import os
import subprocess
from pathlib import Path

from aql.research.btc_rehearsal_receipts import _read
from aql.warehouse.storage import need, seal

COMPONENTS = (
    'aql.research.cycle3_offline',
    'aql.research.cycle3_admission',
    'aql.research.cycle3_census',
    'aql.research.cycle3_positive_fixture',
    'research_wp_r0.aql_factory_e_research_results_store_v1',
    'research_wp_r0.aql_factory_h_research_package_v1',
    'research_wp_r0.aql_archive_custody_bridge_v1',
    'tools.scanner_strategy_b.native15m',
    'tools.scanner_strategy_f.research_e2e_diagnostic',
    'tools.atlas_017_research',
    'research_wp_r0.aql_warehouse_research_export_v1',
    'research_wp_r0.aql_factory_h_generic_signal_adapter_v1',
    'research_wp_r0.strategy_definition',
    'research_wp_r0.strategy_dna_v2',
    'research_wp_r0.indicator_library_v2',
    'tools.scanner_strategy_f.research_strategy_plugin',
    'tools.strategy_service_offline.common',
)


def verify_components(pins, *, track_a_root, track_a_head):
    root = Path(track_a_root)
    need(root.is_absolute() and root.resolve(strict=True) == root, 'REHEARSAL_TRACK_A_PATH')

    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                              check=True, timeout=10,
                              env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'}).stdout

    need(Path(git('rev-parse', '--show-toplevel').decode().strip()) == root
         and git('rev-parse', 'HEAD').decode().strip() == track_a_head
         and not git('status', '--porcelain=v1', '--untracked-files=all'),
         'REHEARSAL_TRACK_A_CHECKOUT')
    need(type(pins) is dict and set(pins) == set(COMPONENTS), 'REHEARSAL_COMPONENT_CENSUS')
    for name, expected in pins.items():
        need(type(expected) is dict and set(expected) == {'path', 'sha256'}, 'REHEARSAL_COMPONENT_PIN')
        actual = Path(importlib.util.find_spec(name).origin)
        need(actual == Path(expected['path']) and actual.is_absolute()
             and actual.resolve(strict=True) == actual
             and seal(_read(actual)) == expected['sha256'], 'REHEARSAL_COMPONENT_PIN')
        if name.startswith('aql.research.cycle3_'):
            need(actual == root / 'src' / Path(*name.split('.')).with_suffix('.py'),
                 'REHEARSAL_TRACK_A_COMPONENT_ORIGIN')
        module = importlib.import_module(name)
        need(Path(module.__file__) == actual and seal(_read(actual)) == expected['sha256'],
             'REHEARSAL_COMPONENT_LOAD')
    verify_loaded_dependencies(track_a_root, track_a_head)


def verify_loaded_dependencies(track_a_root, track_a_head):
    """Check loaded first-party transitive source bytes against the pinned Git tree.

    Common code may be loaded from either reviewed checkout. The Track A
    implementation modules themselves are separately confined to Track A.
    """
    from hashlib import sha1
    import sys

    root = Path(track_a_root)
    local = Path(__file__).resolve().parents[3]
    tree = subprocess.run(['git', '-C', str(root), 'ls-tree', '-rz', track_a_head],
                          capture_output=True, check=True, timeout=10).stdout
    files = {}
    for line in tree.split(b'\0'):
        if not line:
            continue
        meta, relative = line.split(b'\t', 1)
        mode, kind, digest = meta.decode('ascii').split()
        if kind == 'blob' and mode in ('100644', '100755'):
            files[relative.decode()] = digest
    for name, module in tuple(sys.modules.items()):
        if not name.startswith(('aql.', 'tools.', 'research_wp_r0.')) or name.startswith(
            'aql.research.btc_rehearsal_'
        ):
            continue
        loaded = getattr(module, '__file__', None)
        if loaded is None:
            continue
        location = Path(loaded)
        need(location.is_absolute() and location.resolve(strict=True) == location
             and getattr(getattr(module, '__spec__', None), 'origin', None) == loaded
             and (location.is_relative_to(root) or location.is_relative_to(local)),
             'REHEARSAL_TRANSITIVE_DEPENDENCY_ORIGIN')
        relative = location.relative_to(root if location.is_relative_to(root) else local).as_posix()
        raw = _read(location)
        committed = sha1(b'blob ' + str(len(raw)).encode('ascii') + b'\0' + raw).hexdigest()
        need(files.get(relative) == committed, 'REHEARSAL_TRANSITIVE_DEPENDENCY_PIN')
