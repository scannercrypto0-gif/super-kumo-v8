import pytest

from aql.research.btc_rehearsal_evidence import SAFETY
from aql.research.btc_rehearsal_track_a import verify_cycle3_chain
from aql.warehouse.storage import canonical, seal


def pin(value):
    return seal(canonical(value))


def test_unavailable_refusal_linkage_and_cross_run_substitution():
    authority = pin('authority')
    adapter = dict(schema='aql.cycle3.adapter-receipt.v1', **SAFETY,
                   status='UNAVAILABLE', plugin_batch_sha256=None,
                   plan={'authority_sha256': authority})
    factory = dict(schema='aql.cycle3.factory-refusal.v1', **SAFETY,
                   status='UNAVAILABLE', disposition='REFUSE_EVALUATION',
                   authority_sha256=authority, adapter_receipt_sha256=pin(adapter))
    manifest = dict(schema='aql.research-run-manifest.v1', **SAFETY,
                    status='UNAVAILABLE', run_id='fixture',
                    evidence=dict(adapter_sha256=pin(adapter), factory_sha256=pin(factory)))
    args = dict(expected_authority_pin=authority, expected_census_pin=None, expected_run_id='fixture')
    assert verify_cycle3_chain(adapter, pin(adapter), factory, pin(factory), manifest,
                               pin(manifest), **args) == 'UNAVAILABLE'
    changed = dict(factory, adapter_receipt_sha256=pin('other'))
    with pytest.raises(ValueError, match='FACTORY_BINDING'):
        verify_cycle3_chain(adapter, pin(adapter), changed, pin(changed), manifest, pin(manifest), **args)
    changed = dict(manifest, run_id='other')
    with pytest.raises(ValueError, match='MANIFEST_BINDING'):
        verify_cycle3_chain(adapter, pin(adapter), factory, pin(factory), changed, pin(changed), **args)
