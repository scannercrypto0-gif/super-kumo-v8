"""Offline acceptance of the actual combined checkout; never opens host data.

Dependency setup is pinned Git code only. Pytest generates its own fixtures in
Python's system temporary directory; no guard is weakened by redirecting it.
"""
from __future__ import annotations
import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CORE_MAP = 'docs/research/merge-readiness-20261128/core-six-source-map.json'
MIGRATION = 'docs/research/merge-readiness-20261128/accepted-core-pin-migration-v2.json'
WORKFLOW = '.github/workflows/g1-tests.yml'
VERIFIER = 'tools/merge_readiness/run_acceptance.py'
V1_HEAD = '1d1dfe913455d043c4269891e2e713b1e57ffc97'
V1_MAP_SHA = '3d4df89e0fd3e946535b22a8988bb1b0ebf99a0bbd7938e6dce89d93be419b80'
OLD_WORKFLOW_BLOB = '268e1bc3a2b1c11e36b915ef142f2574a7cc1e1f'
OLD_WORKFLOW_SHA = '9c4ed0a5a3140a05824ba43c82327ccd98e7eef96825b40ca0d2e05488a8ba7a'
NEW_WORKFLOW_SHA = '9accad05a1888854a876ce120533164817bb62e0147b23ccfdafd00e69110964'
OLD_INVOCATION = 'pip install --upgrade pip setuptools wheel'
NEW_INVOCATION = 'python -m ' + OLD_INVOCATION
CARRIER_SHA = 'd0559fd16228b40ee1b1c12d90ff1e6ea02376231cdd79763355de07bf20f746'
PROPOSAL = {
    'schema': 'aql.accepted-core-pin-migration.v2',
    'repository': 'scannercrypto0-gif/super-kumo-v8',
    'status': 'PROPOSED',
    'migration': {
        'from': 'V1', 'to': 'V2',
        'historical_head': V1_HEAD, 'historical_map_sha256': V1_MAP_SHA,
        'old_workflow_blob': OLD_WORKFLOW_BLOB,
        'old_workflow_sha256': OLD_WORKFLOW_SHA, 'new_workflow_sha256': NEW_WORKFLOW_SHA,
    },
    'scope': [WORKFLOW, VERIFIER, MIGRATION, 'tools/atlas_preflight.py',
              'tests/test_atlas_preflight.py'],
    'invocation': {'old': OLD_INVOCATION, 'new': NEW_INVOCATION},
    'approval_requirement': {
        'status': 'PENDING',
        'requirement': 'EXTERNAL_AUTHENTICATED_EXACT_CANDIDATE_COMMIT_REVIEW',
        'review_binds': [
            'v2_sha256', 'verifier_sha256', 'old_workflow_sha256', 'new_workflow_sha256',
        ],
        'merge_identity_requirement': 'INDEPENDENTLY_VERIFIED_EXACT_MERGE_PARENTS_AND_TREE',
    },
    'historical_carrier_identity': {
        'schema': 'aql.v1-git-blob-carrier.v1', 'encoding': 'base64',
        'entries': 17, 'canonical_sha256': CARRIER_SHA,
    },
}

PINS = {
    'research-baseline': 'eb49308d61ffdfc24ed5032df2cb541f37c48bfe',
    'warehouse': 'ae60b3e367241fec14753ac78e08147603b7af84',
    'watchdog': '8c7f37287cc6b0f4514a5604b56c6a24b26b5b63',
}
GROUPS = {
 'warehouse': ['tests/test_warehouse.py','tests/test_warehouse_september.py',
    'tests/test_september_correction.py','tests/test_full_history.py',
    'tests/test_resilient_history.py','tests/test_warehouse_registry.py',
    'tests/test_daily_warehouse_watchdog_seam.py','tests/test_warehouse_producer_report.py',
    'tests/test_research_timeframes.py','tests/test_research_forward_core_read.py',
    'tests/test_research_forward_scanner_boundary.py'],
 'realtime': ['tools/realtime_market_feed/test_service.py','tools/realtime_market_feed/test_backfill.py',
    'tools/realtime_market_feed/test_atlas_integration.py','tools/realtime_market_feed/test_acceptance_gates.py',
    'tools/realtime_market_feed/test_forward_research.py','tools/realtime_market_feed/test_cdr_d11b_evidence_class.py',
    'tools/realtime_market_feed/test_cdr_d14_evidence.py',
    'tools/realtime_market_feed/test_settlement.py'],
 'core': ['tests/test_g1_completion.py::test_pipeline_waits_past_one_second_for_bounded_recovery_page',
    'tests/test_cdr_d04_reconnect_budget.py','tests/paper_sim/test_engine.py',
    'tests/test_cdr_d07_empty_recovery.py','tests/test_cdr_d12_ledger_open.py',
    'tests/test_cdr_d18_availability.py','tests/test_core_source_view.py',
    'tests/test_sf_ind_02.py','tests/test_sf_strat_01.py','tests/test_sf_research_int_01.py',
    'tests/test_sf_content_identity.py','tests/test_sf_attempt_ledger.py'],
 'mcp': ['tests/test_atlas_daily_health_evidence.py','tests/test_atlas_ops_watchdog.py',
    'tests/test_atlas_ops_mcp_pilot.py','tests/test_atlas_ops_mcp_freshness.py','tests/test_atlas_early_observation.py'],
}

# Audit continuation: changed Realtime behavior and directly affected consumers.
# Original full-tree610 evidence remains pinned to fc72, never transferred.
GROUPS['audit-realtime'] = GROUPS['realtime'] + [
    'tools/realtime_market_feed/test_native_consumers.py',
    'tools/realtime_market_feed/test_producer_report.py',
]


def git(*args):
    return subprocess.check_output(['git','-C',str(ROOT),*args],text=True).strip()


def prepare(fetch=False):
    for name,pin in PINS.items():
        path=ROOT/'.integration'/name
        if not path.exists():
            if fetch:
                subprocess.run(['git','-C',str(ROOT),'fetch','--no-tags','origin',pin],check=True)
            subprocess.run(['git','-C',str(ROOT),'worktree','add','--detach',str(path),pin],check=True)
        head=subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'],text=True).strip()
        if head!=pin:raise ValueError('DEPENDENCY_HEAD_MISMATCH:'+name)
        subprocess.run(['git','-C',str(path),'diff','--exit-code','HEAD','--'],check=True)
    staged=ROOT/'.integration/research-kernel'
    if not staged.exists():
        cmd=[sys.executable,str(ROOT/'.integration/research-baseline/tools/first_research_cycle/stage_dependencies.py'),
             '--output',str(staged)]
        if fetch:cmd.append('--fetch')
        subprocess.run(cmd,check=True,cwd=ROOT)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def evidence_git(repo, *args, index=None, data=None):
    # This verifier reads only local objects, including in partial clones.
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_NO_REPLACE_OBJECTS='1')
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    return subprocess.check_output(
        ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', str(repo), *args],
        env=env, input=data)


def git_blob(repo, name):
    return evidence_git(repo, 'cat-file', 'blob', name)


def load_v1_map(repo):
    mapping = git_blob(repo, f'HEAD:{CORE_MAP}')
    checked_out = (repo / CORE_MAP).read_bytes()
    if sha256(mapping) != V1_MAP_SHA or checked_out not in (
            mapping, mapping.replace(b'\n', b'\r\n')):
        raise ValueError('ACCEPTED_CORE_SOURCE_PIN_MISMATCH')
    document = json.loads(mapping)
    entries = document['accepted_files']
    if document['accepted_core_head'] != V1_HEAD or len(entries) != 17:
        raise ValueError('ACCEPTED_CORE_SOURCE_PIN_MISMATCH')
    return entries


def validate_blob(entry, raw):
    blob_header = f'blob {len(raw)}\0'.encode('ascii')
    if (hashlib.sha1(blob_header + raw, usedforsecurity=False).hexdigest() != entry['git_blob']
            or sha256(raw) != entry['sha256']):
        raise ValueError('ACCEPTED_CORE_BYTES_MISMATCH:' + entry['path'])


def verify_v1_carrier(repo, entries, carrier):
    if type(carrier) is not dict or set(carrier) != {entry['path'] for entry in entries}:
        raise ValueError('ACCEPTED_CORE_CARRIER_MEMBERSHIP')
    digest = sha256(json.dumps(carrier, sort_keys=True, separators=(',', ':')).encode('ascii'))
    if digest != CARRIER_SHA:
        raise ValueError('ACCEPTED_CORE_CARRIER_PIN_MISMATCH')
    historical = {}
    for entry in entries:
        path = entry['path']
        item = carrier[path]
        if type(item) is not dict or set(item) != {'size', 'base64'}:
            raise ValueError('ACCEPTED_CORE_CARRIER_FORMAT:' + path)
        try:
            raw = base64.b64decode(item['base64'], validate=True)
        except (TypeError, ValueError, binascii.Error) as exc:
            raise ValueError('ACCEPTED_CORE_CARRIER_FORMAT:' + path) from exc
        if type(item['size']) is not int or item['size'] != len(raw):
            raise ValueError('ACCEPTED_CORE_CARRIER_SIZE:' + path)
        validate_blob(entry, raw)
        # Batch-check reports an absent object explicitly. Other object or Git
        # failures propagate, so damaged local evidence cannot silently fall back.
        oid = entry['git_blob']
        info = evidence_git(repo, 'cat-file', '--batch-check',
                            data=(oid + '\n').encode('ascii')).strip()
        if info != f'{oid} missing'.encode('ascii'):
            local = git_blob(repo, oid)
            if info != f'{oid} blob {len(raw)}'.encode('ascii') or local != raw:
                raise ValueError('ACCEPTED_CORE_CARRIER_LOCAL_CONFLICT:' + path)
            raw = local
        historical[path] = raw
    return historical


def core_evidence(count, *, adapted=False):
    return {'accepted_core_head': V1_HEAD, 'source_mapping_sha256': V1_MAP_SHA,
            'exact_accepted_files': count, 'adapted': adapted, 'pinned_296_kernel_changed': False}


def verify_operational_core(repo):
    """Verify the V1 operational pin. Stage 1 has no V2 release path."""
    if (repo / MIGRATION).exists() or (repo / MIGRATION).is_symlink():
        raise ValueError('ACCEPTED_CORE_V2_OPERATIONAL_RELEASE_UNAVAILABLE')
    entries = load_v1_map(repo)
    for entry in entries:
        validate_blob(entry, (repo / entry['path']).read_bytes())
    return core_evidence(len(entries))


def verify_accepted_core_bytes():
    """Engineering validation for the combined acceptance workflow."""
    if not ((ROOT / MIGRATION).exists() or (ROOT / MIGRATION).is_symlink()):
        return verify_operational_core(ROOT)
    entries = load_v1_map(ROOT)
    report, historical = verify_migration_candidate(entries)
    for entry in entries:
        path = entry['path']
        current = (ROOT / path).read_bytes()
        if path == WORKFLOW:
            verify_workflow_proposal(entry, historical[path], current)
        else:
            validate_blob(entry, current)
    evidence = core_evidence(len(entries) - 1, adapted=True)
    evidence['migration_candidate'] = report
    return evidence


def verify_workflow_proposal(entry, historical, current):
    invocation = ('        run: ' + OLD_INVOCATION + '\n').encode()
    replacement = ('        run: ' + NEW_INVOCATION + '\n').encode()
    if (entry['git_blob'] != OLD_WORKFLOW_BLOB or entry['sha256'] != OLD_WORKFLOW_SHA
            or historical.count(invocation) != 1
            or current != historical.replace(invocation, replacement)
            or sha256(current) != NEW_WORKFLOW_SHA):
        raise ValueError('ACCEPTED_CORE_WORKFLOW_MIGRATION_MISMATCH')


# The reversible delta identifies the complete pinned base tree even when
# its commit is absent from an offline shallow checkout.
BASE_TREE = '91fe46affd3f2799fed8b05f4650515ad2e1e8ad'
BASE_BLOBS = {
    WORKFLOW: OLD_WORKFLOW_BLOB,
    VERIFIER: 'eb0d430c4af949c1aed3e95e4549aaf167b7955d',
    'tools/atlas_preflight.py': 'bdd417ce008cf03bdf18418303d7d52910e46c59',
    'tests/test_atlas_preflight.py': 'b668328da04bae7a1c49e79a081af0041d34db1f',
}


def verify_migration_scope(repo, head):
    if evidence_git(repo, 'status', '--porcelain', '--untracked-files=all'):
        raise ValueError('ACCEPTED_CORE_MIGRATION_SCOPE_MISMATCH')
    for path in PROPOSAL['scope']:
        if not evidence_git(repo, 'ls-tree', head, '--', path).startswith(b'100644 blob '):
            raise ValueError('ACCEPTED_CORE_MIGRATION_FILE_MODE_MISMATCH:' + path)
    with tempfile.TemporaryDirectory(prefix='aql-migration-scope-') as tmp:
        index = Path(tmp) / 'index'
        evidence_git(repo, 'read-tree', head, index=index)
        for path, blob in BASE_BLOBS.items():
            if evidence_git(repo, 'rev-parse', f'{head}:{path}').strip() == blob.encode():
                raise ValueError('ACCEPTED_CORE_MIGRATION_SCOPE_MISMATCH')
        # hash-object is unnecessary: these cache entries name immutable
        # original objects, even when their contents are absent locally.
        replacements = ''.join(f'100644 {blob}\t{path}\n' for path, blob in BASE_BLOBS.items())
        evidence_git(repo, 'update-index', '--index-info', index=index,
                     data=replacements.encode('ascii'))
        evidence_git(repo, 'update-index', '--force-remove', '--', MIGRATION, index=index)
        restored = evidence_git(repo, 'write-tree', '--missing-ok', index=index).strip()
        if restored != BASE_TREE.encode('ascii'):
            raise ValueError('ACCEPTED_CORE_MIGRATION_SCOPE_MISMATCH')


def verify_migration_candidate(entries):
    head = evidence_git(ROOT, 'rev-parse', 'HEAD').decode('ascii').strip()
    verify_migration_scope(ROOT, head)
    record = git_blob(ROOT, f'{head}:{MIGRATION}')
    document = json.loads(record)
    carrier = document.pop('historical_carrier', None)
    # Checking canonical bytes rejects duplicate keys and non-declarative claims.
    canonical = (json.dumps({**PROPOSAL, 'historical_carrier': carrier}, indent=2) + '\n').encode()
    if document != PROPOSAL or record != canonical:
        raise ValueError('ACCEPTED_CORE_MIGRATION_DOCUMENT_MISMATCH')
    historical = verify_v1_carrier(ROOT, entries, carrier)
    return {
        'schema': 'aql.accepted-core-pin-migration.candidate-integrity.v2',
        'candidate_head': head,
        'candidate_integrity': 'VERIFIED',
        'release_status': 'PENDING',
        'operational_acceptance': 'NOT_AUTHORIZED',
        'v2_sha256': sha256(record),
        'carrier_sha256': CARRIER_SHA,
        'verifier_sha256': sha256(git_blob(ROOT, f'{head}:{VERIFIER}')),
        'old_workflow_sha256': OLD_WORKFLOW_SHA,
        'new_workflow_sha256': NEW_WORKFLOW_SHA,
    }, historical


def verify_code_rollback():
    """Reverse the exact checkout delta in a private Git index, never files."""
    base='0dad5acc17172754b741b0e8a97d911436c9f4c5'
    with tempfile.TemporaryDirectory(prefix='aql-code-rollback-') as tmp:
        index=Path(tmp)/'index'
        env={**os.environ,'GIT_INDEX_FILE':str(index)}
        subprocess.run(['git','-C',str(ROOT),'read-tree','HEAD'],env=env,check=True)
        delta=subprocess.check_output(['git','-C',str(ROOT),'diff','--binary','HEAD',base])
        if delta:
            subprocess.run(['git','-C',str(ROOT),'apply','--cached','--binary','-'],
                           input=delta,env=env,check=True)
        restored=subprocess.check_output(['git','-C',str(ROOT),'write-tree'],env=env,text=True).strip()
        if restored!=git('rev-parse',base+'^{tree}'):
            raise ValueError('CODE_ROLLBACK_TREE_MISMATCH')
        return {'status':'PASS_PRIVATE_INDEX_REVERSE_PATCH','base':base,
                'restored_tree':restored,'working_files_modified':False,
                'host_or_data_rollback_executed':False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prepare',action='store_true');p.add_argument('--fetch-code',action='store_true')
    p.add_argument('--group',choices=tuple(GROUPS)+('all',),default='all')
    p.add_argument('--output',type=Path,default=ROOT/'integration-acceptance.json')
    a=p.parse_args()
    core_sources=verify_accepted_core_bytes()
    if a.prepare:prepare(a.fetch_code)
    selected=[g for g in GROUPS if g!='audit-realtime'] if a.group=='all' else [a.group]
    tests=[t for group in selected for t in GROUPS[group]]
    # Add only explicitly owned new integration seams, never arbitrary test files.
    for pattern in ('tools/realtime_market_feed/test_native_consumers.py',
                    'tools/realtime_market_feed/test_producer_report.py',
                    'tests/test_mcp_producer_link.py','tests/test_mcp_refresh.py',
                    'tests/test_integrated_core_origins.py'):
        if (ROOT/pattern).is_file() and a.group=='all':tests.append(pattern)
    if not all((ROOT/t.split('::',1)[0]).is_file() for t in tests):raise ValueError('REQUIRED_TEST_MODULE_MISSING')
    env={**os.environ,'PYTHONPATH':os.pathsep.join((str(ROOT/'src'),str(ROOT/'tools'),str(ROOT))),
         'BINANCE_LIVE_TEST':'0','PYTHONDONTWRITEBYTECODE':'1'}
    rollback=verify_code_rollback()
    result=subprocess.run([sys.executable,'-B','-m','pytest','-q','--timeout=300',
                          '--junitxml=integration-junit.xml',*tests],cwd=ROOT,env=env)
    evidence={'schema':'aql.integrated-merge.synthetic-acceptance.v1',
        'evidence_grade':'SYNTHETIC_TESTED','tested_checkout_commit':git('rev-parse','HEAD'),
        'tested_tree':git('rev-parse','HEAD^{tree}'),'python':sys.version.split()[0],
        'platform':sys.platform,'pytest_exit':result.returncode,'core_sources':core_sources,'code_rollback':rollback,'test_modules':tests,
        'dependency_pins':PINS,'host_inspected':False,'original_e2e_run':False,
        'independent_audit_accepted':False,'orders':0,'trading_authority':'NONE'}
    if core_sources['adapted']:
        evidence['schema'] = 'aql.integrated-merge.synthetic-candidate-validation.v2'
    a.output.write_text(json.dumps(evidence,indent=2)+'\n',encoding='utf-8')
    raise SystemExit(result.returncode)

if __name__=='__main__':main()
