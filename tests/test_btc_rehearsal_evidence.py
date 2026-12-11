import pytest

from aql.research.btc_rehearsal_evidence import SAFETY, verify_predecessor, verify_warehouse_attestations
from aql.warehouse.storage import canonical, seal


def pin(value):
    return seal(canonical(value))


def receipt(**changes):
    return dict(dict(schema='aql.rehearsal.stage-receipt.v1', stage_id='verify-factory',
                     integration_run_id='run', status='PASS', output_sha256=pin('output'),
                     command_sha256=pin('factory'), previous_receipt_sha256=pin('adapter'),
                     log_sha256=pin('log'), **SAFETY), **changes)


@pytest.mark.parametrize('changes', [
    {'status': 'REFUSED'}, {'integration_run_id': 'other'},
    {'stage_id': 'run-offline-adapter'}, {'command_sha256': pin('other')},
    {'orders': False},
])
def test_stage4_refuses_resealed_invalid_factory_predecessor(changes):
    predecessor = receipt(**changes)
    with pytest.raises(ValueError, match='PREDECESSOR_REFUSED'):
        verify_predecessor('reconcile-census', integration_run_id='run', receipt=predecessor,
                           receipt_pin=pin(predecessor), command_pin=pin('factory'))


def test_chain_requires_original_receipt_digest():
    predecessor = receipt()
    args = dict(integration_run_id='run', receipt=predecessor,
                receipt_pin=pin(predecessor), command_pin=pin('factory'))
    verify_predecessor('reconcile-census', **args)
    predecessor['log_sha256'] = pin('substituted')
    with pytest.raises(ValueError, match='PIN_MISMATCH'):
        verify_predecessor('reconcile-census', **args)


def test_final_readback_compares_independently_pinned_attestations():
    before = dict(schema='aql.rehearsal.warehouse-attestation.v1', integration_run_id='run',
                  source_identity='source', phase='BEFORE', inventory_sha256=pin('inventory'),
                  inventory_scope_sha256=pin('scope'))
    after = dict(before, phase='AFTER')
    verify_warehouse_attestations(before, pin(before), after, pin(after),
                                  integration_run_id='run', source_identity='source')
    after['inventory_sha256'] = pin('changed')
    with pytest.raises(ValueError, match='WAREHOUSE_CHANGED'):
        verify_warehouse_attestations(before, pin(before), after, pin(after),
                                      integration_run_id='run', source_identity='source')


@pytest.mark.parametrize('snapshot', [None, b'changed', b'detached fixture'])
def test_snapshot_byte_binding(snapshot):
    from aql.research.btc_rehearsal_evidence import verify_snapshot

    digest = seal(b'detached fixture')
    manifest = dict(schema='aql.rehearsal.snapshot-export.v1', symbol='BTCUSDT', interval='15m',
                    source_identity='fixture', snapshot_sha256=digest,
                    start_ms=0, end_ms=30 * 86_400_000, gap_ledger_sha256=pin('ledger'))
    args = (snapshot, digest, manifest, pin(manifest))
    scope = dict(source_identity='fixture', start_ms=0, end_ms=30 * 86_400_000)
    if snapshot == b'detached fixture':
        verify_snapshot(*args, **scope)
    else:
        with pytest.raises(ValueError, match='SNAPSHOT_MISSING_OR_CHANGED'):
            verify_snapshot(*args, **scope)


@pytest.mark.parametrize(('case', 'reason'), [
    ('valid', None), ('absent', 'SNAPSHOT_MISSING_OR_CHANGED'),
    ('tampered', 'SNAPSHOT_MISSING_OR_CHANGED'), ('overlap', 'ISOLATION_OVERLAP'),
    ('hardlink', 'SNAPSHOT_FILE'),
])
def test_isolated_snapshot_path(tmp_path, case, reason):
    from aql.research.btc_rehearsal_evidence import read_isolated_snapshot

    expected = b'approved detached fixture'
    original = tmp_path / 'original'
    approved = original if case == 'overlap' else tmp_path / 'snapshot'
    approved.mkdir()
    snapshot = approved / 'snapshot.json'
    if case != 'absent':
        snapshot.write_bytes(b'modified' if case == 'tampered' else expected)
    if case == 'hardlink':
        (tmp_path / 'alias.json').hardlink_to(snapshot)
    start, end = 0, 30 * 86_400_000
    manifest = dict(schema='aql.rehearsal.snapshot-export.v1', symbol='BTCUSDT', interval='15m',
                    source_identity='fixture', snapshot_sha256=seal(expected),
                    start_ms=start, end_ms=end, gap_ledger_sha256=pin('ledger'))
    args = dict(original_root=original, staging_root=tmp_path / 'staging',
                snapshot_pin=seal(expected), manifest=manifest, manifest_pin=pin(manifest),
                source_identity='fixture', start_ms=start, end_ms=end)
    if reason:
        with pytest.raises(ValueError, match=reason):
            read_isolated_snapshot(approved, **args)
    else:
        assert read_isolated_snapshot(approved, **args) == expected
        assert not original.exists()
