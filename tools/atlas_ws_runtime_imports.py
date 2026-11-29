"""Read-only deployed import parity; never invokes a source collection mode."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time

BASE = 'd072544427d6b08473c88b2e36d5857cfd8581dc'
TRANSPORT = '0a45cb6de6027b6fba54320e07b0faf3317a5382'
REQUIRED_MODULES = (
    'aql.journal.durable_journal', 'aql.observation.contracts',
    'aql.observation.prospective', 'aql.storage.operational_store',
    'research_wp_r0.aql_factory_prospective_read_v1',
    'tools.atlas_live_research_cycle', 'tools.atlas_prospective_observe',
    'tools.atlas_single_receipt', 'tools.atlas_single_receipt_runner',
    'tools.atlas_research_lease', 'tools.binance_live_feed.quota',
    'tools.binance_live_feed.run_pilot', 'tools.binance_live_feed.feed',
    'tools.binance_live_feed.ephemeral', 'tools.binance_live_feed.session',
    'tools.binance_live_feed.simulation', 'tools.binance_live_feed.consumer',
    'tools.binance_live_feed.interface', 'aql.models.bar',
    'tools.atlas_ws_receive_diagnostics', 'tools.atlas_ws_continuity',
)
REQUIRED_MODULES += tuple('research_wp_r0.'+name for name in (
    'aql_archive_custody_bridge_v1','aql_authenticated_historical_admission_v1',
    'aql_core_backbone_local_v1','aql_core_chronology_universe_evidence_v1',
    'aql_core_research_query_seam_v1','aql_factory_historical_rule_projection',
    'aql_factory_research_seal_v1','aql_native_binance_zip_v1',
    'aql_native_price_custody_query_v1','historical_library','indicator_library',
    'indicator_library_v2','strategy_definition'))
REQUIRED_MODULES += ('tools.scanner_strategy_f.research_e2e_diagnostic','tools.strategy_service_offline.common')
REQUIRED_MODULES += tuple('src.aql.'+name for name in (
    'archive.backup','archive.contracts','archive.local','archive.offline',
    'delivery.authority','delivery.store_binding','g1_integrity','journal.durable_journal',
    'lanes','models.bar','recovery.gap_recovery','recovery.rest_budget','storage.operational_store'))

RESOLVE = r'''
import importlib.machinery,json,sys,types
result=[]
for name in json.loads(sys.argv[1]):
    search=None;spec=None
    for number,part in enumerate(name.split('.'),1):
        spec=importlib.machinery.PathFinder.find_spec('.'.join(name.split('.')[:number]),search)
        if spec is None:break
        search=spec.submodule_search_locations
        if search is not None:
            # Namespace child resolution needs parent.__path__; install a plain
            # stub, never execute the parent's unverified __init__.py.
            stub=types.ModuleType('.'.join(name.split('.')[:number]));stub.__path__=list(search)
            sys.modules[stub.__name__]=stub;search=stub.__path__
    result.append(dict(module=name,origin=spec.origin if spec else None,
                       namespace_paths=list(spec.submodule_search_locations or ()) if spec else []))
print(json.dumps(result,ensure_ascii=True))
'''


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def bounded_child(argv, *, cwd, env, timeout=30, stdout_cap=65536, stderr_cap=65536):
    """Drain both pipes with fixed memory and kill on overflow/deadline."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    output = {}; overflow = threading.Event()
    def drain(name, stream, limit):
        data = stream.read(limit+1)
        output[name] = data
        if len(data)>limit:
            overflow.set()
            try:process.kill()
            except OSError:pass
    threads = [threading.Thread(target=drain,args=(name,stream,limit),daemon=True)
               for name,stream,limit in (('stdout',process.stdout,stdout_cap),('stderr',process.stderr,stderr_cap))]
    for thread in threads:thread.start()
    timeout_hit = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timeout_hit = True;process.kill();process.wait(timeout=5)
    finally:
        for thread in threads:thread.join(timeout=.2)
        # A descendant may retain the pipe. Closing its BufferedReader while a
        # drain owns the lock can itself block; leave live daemon drains to EOF.
        for thread,stream in zip(threads,(process.stdout,process.stderr)):
            if not thread.is_alive():stream.close()
    return dict(exit_code=process.returncode,stdout=output.get('stdout',b''),
                stderr=output.get('stderr',b''),timed_out=timeout_hit,
                output_bound_exceeded=overflow.is_set(),pipe_drain_incomplete=any(t.is_alive() for t in threads))


def origin_safe(path, tree):
    path = Path(path).absolute()
    if not path.is_relative_to(tree) or '..' in path.parts:
        return False
    for node in (path,*path.parents):
        if node.is_symlink() or (node.exists() and getattr(node.lstat(),'st_file_attributes',0)&1024):
            return False
    return path.is_file() and path.stat().st_nlink==1 and path.stat().st_size<=8*1024*1024


def expected_pin(repo, relative, *, timeout=5):
    version = TRANSPORT if relative.startswith('tools/binance_live_feed/') else BASE
    try:
        data = subprocess.check_output(['git','-C',str(repo),'show',version+':'+relative],
                                       stderr=subprocess.DEVNULL,timeout=timeout)
        return sha(data)
    except (subprocess.SubprocessError,OSError):
        return None


def probe(cfg, repo, *, timeout=20):
    """Resolve origins without loading packages; execute --help only after pins."""
    tree = Path(cfg['tree']).absolute()
    deadline = time.monotonic()+timeout
    env = {**os.environ,'PYTHONPATH':os.pathsep.join((str(tree/'src'),str(tree))),
           'PYTHONDONTWRITEBYTECODE':'1','PYTHONIOENCODING':'utf-8','PYTHONUTF8':'1'}
    names = list(dict.fromkeys('.'.join(name.split('.')[:number])
                              for name in REQUIRED_MODULES
                              for number in range(1,len(name.split('.'))+1)))
    result = dict(schema='atlas.ws.runtime-import-parity.v1', status='BLOCKED',
                  invocation='DEPLOYED_PYTHON_TREE_SRC_TREE_CWD_HELP_ONLY',
                  pythonpath_sha256=sha(env['PYTHONPATH'].encode()),
                  inherited_pythonhome_present=bool(env.get('PYTHONHOME')),
                  modules=[],network_calls=0,writes=0,source_invocations=0,
                  parity_scope='PINNED_ENTRYPOINT_AND_KNOWN_STATIC_LOCAL_IMPORT_CLOSURE',
                  collector_operational_readiness='NOT_ATTESTED',
                  root_cause='ROOT_CAUSE_NOT_PROVEN',orders=0,trading_authority='NONE')
    if not tree.is_dir() or not Path(cfg['python']).is_absolute():
        return {**result,'reason':'DEPLOYED_INTERPRETER_OR_TREE_UNRESOLVED'}
    try:
        resolution = bounded_child([cfg['python'],'-B','-c',RESOLVE,json.dumps(names)],
                                   cwd=tree,env=env,timeout=max(.1,deadline-time.monotonic()))
    except OSError:
        return {**result,'reason':'DEPLOYED_INTERPRETER_START_FAILED'}
    result['resolver_exit_code'] = resolution['exit_code']
    result['resolver_stdout_sha256'] = sha(resolution['stdout'])
    result['resolver_stderr_sha256'] = sha(resolution['stderr'])
    if resolution['timed_out'] or resolution['output_bound_exceeded'] or resolution['pipe_drain_incomplete']:
        return {**result,'reason':'IMPORT_RESOLVER_TIMEOUT_OR_OUTPUT_BOUND'}
    if resolution['exit_code']:
        return {**result,'reason':'IMPORT_RESOLVER_FAILED'}
    try:
        origins = json.loads(resolution['stdout'])
        if type(origins) is not list or [r['module'] for r in origins] != names:
            raise ValueError('origin census')
    except (ValueError,TypeError,KeyError):
        return {**result,'reason':'IMPORT_RESOLVER_SCHEMA'}
    bindings = {}
    for binding in cfg['files']:
        p = Path(binding['path'])
        # Existing operator already validates relative paths against task WD;
        # unresolved relative dependency pins do not become authority here.
        if p.is_absolute():bindings[os.path.normcase(str(p.absolute()))]=binding['sha256']
    missing = False
    for row in origins:
        if time.monotonic()>=deadline:
            return {**result,'reason':'RUNTIME_IMPORT_CHECK_TIMEOUT'}
        origin = row['origin'];entry=dict(module=row['module'],manifest_pin_verified=False)
        if not origin and row.get('namespace_paths'):
            directories=[Path(value).absolute() for value in row['namespace_paths']]
            verified=bool(directories) and all(p.is_relative_to(tree) and p.is_dir() and
                not any(node.is_symlink() or (node.exists() and getattr(node.lstat(),'st_file_attributes',0)&1024)
                        for node in (p,*p.parents)) for p in directories)
            entry.update(status='VERIFIED_NAMESPACE' if verified else 'EXTERNAL_NAMESPACE',
                         manifest_pin_verified=verified,namespace_locations=len(directories))
            missing |= not verified
        elif not origin:
            entry['status']='MISSING';missing=True
        elif not origin_safe(origin,tree):
            entry['status']='EXTERNAL_OR_UNSAFE_ORIGIN';missing=True
        else:
            p=Path(origin).absolute();relative=p.relative_to(tree).as_posix()
            pin=bindings.get(os.path.normcase(str(p)))
            source='INSTALLED_CONFIG_MANIFEST'
            if pin is None:
                pin=expected_pin(repo,relative,timeout=max(.1,min(5,deadline-time.monotonic())));source='EXACT_REUSED_BASE_SOURCE'
            actual=sha(p.read_bytes())
            entry.update(origin_relative=relative,actual_sha256=actual,
                         expected_sha256=pin,pin_source=source,
                         manifest_pin_verified=pin is not None and pin==actual)
            entry['status']='VERIFIED' if entry['manifest_pin_verified'] else 'UNPINNED_OR_MISMATCHED'
            missing |= not entry['manifest_pin_verified']
        result['modules'].append(entry)
    if missing:
        return {**result,'reason':'RUNTIME_REQUIRED_MODULE_MISSING_OR_UNVERIFIED'}
    # Production entry point/imports, exact interpreter/cwd/PYTHONPATH. argparse
    # --help exits before fixture reads, plan/run, SQLite or websocket actions.
    if time.monotonic()>=deadline:
        return {**result,'reason':'RUNTIME_IMPORT_CHECK_TIMEOUT'}
    help_run=bounded_child([cfg['python'],'-B','-m','tools.atlas_live_research_cycle','--help'],
                           cwd=tree,env=env,timeout=max(.1,deadline-time.monotonic()))
    result.update(help_exit_code=help_run['exit_code'],help_stdout_sha256=sha(help_run['stdout']),
                  help_stderr_sha256=sha(help_run['stderr']))
    if help_run['timed_out'] or help_run['output_bound_exceeded'] or help_run['pipe_drain_incomplete']:
        return {**result,'reason':'IMPORT_HELP_TIMEOUT_OR_OUTPUT_BOUND'}
    if help_run['exit_code']:
        exception = re.search(rb"(?:^|\n)(ModuleNotFoundError|ImportError|SyntaxError|ValueError|OSError):",help_run['stderr'])
        return {**result,'reason':'PRODUCTION_IMPORT_ENTRYPOINT_FAILED',
                'exception_class':exception[1].decode() if exception else 'UNCLASSIFIED'}
    return {**result,'status':'PASS','reason':'DEPLOYED_IMPORT_PARITY_PASS'}


def failure_evidence(root, slot, config_pin, cycle_pin):
    """Read only new, bounded hash-addressed envelopes, never arbitrary traces."""
    root=Path(root).absolute();state=root/'segments'/str(slot)
    paths=list(state.glob('child-failure-*.json'))
    result=dict(schema='atlas.ws.child-failure-inventory.v1',status='NOT_RETAINED',
                slot_ms=slot,records=[],historical_causality='NOT_INFERRED',writes=0)
    if len(paths)>4:return {**result,'status':'BLOCKED','reason':'FAILURE_EVIDENCE_COUNT_BOUND'}
    expected={'schema','phase','child_exit_code','slot_ms','observed_ms','config_sha256','cycle_sha256',
        'exception_class','missing_module','captured_lines','capture_utf16_units','capture_truncated',
        'digest_scope','capture_sha256','raw_output_retained','historical_causality','orders','trading_authority','sha256'}
    classes={'UNCLASSIFIED','ModuleNotFoundError','ImportError','SyntaxError','ValueError','TimeoutError',
             'ConnectionResetError','PermissionError','OSError','MemoryError'}
    allowed={'aql','aql.observation','aql.journal','aql.storage','tools','research_wp_r0','websocket',
             *REQUIRED_MODULES,'UNRECOGNIZED_MODULE'}
    def unique(items):
        out={}
        for key,value in items:
            if key in out:raise ValueError('duplicate')
            out[key]=value
        return out
    for path in sorted(paths):
        try:
            if not origin_safe(path,root) or path.stat().st_size>8192:raise ValueError('bound')
            raw=path.read_bytes();row=json.loads(raw,object_pairs_hook=unique)
            if set(row)!=expected:raise ValueError('schema')
            body={k:v for k,v in row.items() if k!='sha256'}
            seal=sha(json.dumps(body,separators=(',',':'),ensure_ascii=False).encode())
            if (row['schema']!='atlas.ws.child-failure.v1' or row['sha256']!=seal or
                path.name!=f"child-failure-{row['phase']}-{seal}.json" or row['phase'] not in ('PLAN','LIVE') or
                type(row['slot_ms']) is not int or row['slot_ms']!=slot or
                type(row['observed_ms']) is not int or row['observed_ms']<slot or
                type(row['child_exit_code']) is not int or row['child_exit_code']==0 or
                type(row['captured_lines']) is not int or not 0<=row['captured_lines']<=512 or
                type(row['capture_utf16_units']) is not int or not 0<=row['capture_utf16_units']<=65536 or
                type(row['capture_truncated']) is not bool or row['raw_output_retained'] is not False or
                row['digest_scope']!='BOUNDED_NORMALIZED_MERGED_STREAM_PREFIX' or
                row['historical_causality']!='NOT_INFERRED' or type(row['orders']) is not int or
                row['orders']!=0 or row['trading_authority']!='NONE' or
                row['exception_class'] not in classes or row['missing_module'] not in allowed|{None} or
                not all(type(row[k]) is str and re.fullmatch('[a-f0-9]{64}',row[k]) for k in
                        ('config_sha256','cycle_sha256','capture_sha256'))):raise ValueError('scope')
            result['records'].append({**row,'artifact_sha256':sha(raw),
                'matches_current_runtime':row['config_sha256']==config_pin and row['cycle_sha256']==cycle_pin})
        except (ValueError,TypeError,KeyError,OSError,RecursionError):
            return {**result,'status':'BLOCKED','reason':'FAILURE_EVIDENCE_INVALID'}
    return {**result,'status':'VERIFIED_LOCAL_ENVELOPE' if paths else 'NOT_RETAINED'}
