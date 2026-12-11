"""Contract checks for staging Cycle 3 output in a rehearsal receipt chain."""

from aql.research.btc_rehearsal_evidence import SAFETY, _verify_pin
from aql.warehouse.storage import canonical, need, seal


def verify_cycle3_chain(adapter, adapter_pin, factory, factory_pin, manifest, manifest_pin, *,
                        expected_authority_pin, expected_census_pin, expected_run_id):
    """Verify actual adapter / Factory / manifest linkage and preserve refusals.

    Pins are independently supplied. Stage 3 still has to recreate the
    Factory result from the original source and authority files before its
    digest can be supplied here.
    """
    for document, pin in ((adapter, adapter_pin), (factory, factory_pin), (manifest, manifest_pin)):
        _verify_pin(document, pin)
        need(type(document) is dict and all(type(document.get(key)) is type(value)
             and document[key] == value for key, value in SAFETY.items()), 'REHEARSAL_CYCLE3_SAFETY')
    need(adapter['schema'] == 'aql.cycle3.adapter-receipt.v1'
         and adapter['plan']['authority_sha256'] == expected_authority_pin
         and factory['authority_sha256'] == expected_authority_pin
         and factory['adapter_receipt_sha256'] == adapter_pin,
         'REHEARSAL_CYCLE3_FACTORY_BINDING')
    need(adapter['plan'].get('census_sha256') == expected_census_pin
         and factory.get('census_sha256') == expected_census_pin,
         'REHEARSAL_CYCLE3_CENSUS_BINDING')
    expected_evidence = dict(adapter_sha256=adapter_pin, factory_sha256=factory_pin)
    if expected_census_pin is not None:
        expected_evidence['census_sha256'] = expected_census_pin
    status = adapter['status']
    need(status in ('PASS', 'PARTIAL', 'UNAVAILABLE')
         and status == factory['status'] == manifest['status']
         and manifest['schema'] == 'aql.research-run-manifest.v1'
         and manifest['run_id'] == expected_run_id
         and manifest['evidence'] == expected_evidence,
         'REHEARSAL_CYCLE3_MANIFEST_BINDING')
    if factory['schema'] == 'aql.cycle3.factory-refusal.v1':
        need(status == 'UNAVAILABLE'
             and factory['disposition'] == 'REFUSE_EVALUATION'
             and adapter['plugin_batch_sha256'] is None, 'REHEARSAL_CYCLE3_REFUSAL')
    else:
        need(factory['schema'] == 'aql.cycle3.factory-admission.v1'
             and adapter['reconciliation']['census_sha256'] == expected_census_pin
             and seal(canonical(adapter['signal_batch'])) == factory['plugin_batch_sha256']
             == adapter['plugin_batch_sha256']
             and (status != 'PASS' or (factory['disposition'] == 'VERIFIED_RESEARCH_SIGNALS'
                                      and adapter['reconciliation']['status'] == 'PASS')),
             'REHEARSAL_CYCLE3_ADMISSION')
    return status
