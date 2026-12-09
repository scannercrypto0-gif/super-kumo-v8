"""Read-only evidence verification primitives for the BTC 15m rehearsal.

Pins must come from the independent run-plan store, outside stage outputs.
This module does not open the original Warehouse or issue stage receipts.
"""
import re

from aql.holdout import HOLDOUT_START_MS
from aql.warehouse.storage import canonical, need, seal

STAGES = (
    'attest-environment', 'verify-data-window', 'commit-opportunity-census',
    'run-offline-adapter', 'verify-factory', 'reconcile-census',
    'complete-research-manifest', 'verify-final-integrity',
)
SAFETY = {'holdout_start_ms': HOLDOUT_START_MS, 'orders': 0, 'trading_authority': 'NONE'}
PIN = re.compile(r'[0-9a-f]{64}')


def _is_pin(value):
    return type(value) is str and PIN.fullmatch(value) is not None


def _verify_pin(value, pin):
    need(_is_pin(pin) and seal(canonical(value)) == pin, 'REHEARSAL_PIN_MISMATCH')


def verify_predecessor(stage, *, integration_run_id, receipt=None, receipt_pin=None,
                       command_pin=None):
    """Verify the immediate successful predecessor against independent pins."""
    need(type(integration_run_id) is str and bool(integration_run_id.strip())
         and stage in STAGES, 'REHEARSAL_RUN_OR_STAGE')
    index = STAGES.index(stage)
    if index == 0:
        need(receipt is None and receipt_pin is None and command_pin is None,
             'REHEARSAL_UNEXPECTED_PREDECESSOR')
        return
    _verify_pin(receipt, receipt_pin)
    need(type(receipt) is dict and receipt.get('schema') == 'aql.rehearsal.stage-receipt.v1'
         and receipt.get('integration_run_id') == integration_run_id
         and receipt.get('stage_id') == STAGES[index - 1]
         and receipt.get('status') == 'PASS'
         and _is_pin(command_pin) and receipt.get('command_sha256') == command_pin
         and _is_pin(receipt.get('output_sha256')) and _is_pin(receipt.get('log_sha256'))
         and all(type(receipt.get(k)) is type(v) and receipt[k] == v for k, v in SAFETY.items()),
         'REHEARSAL_PREDECESSOR_REFUSED')
    previous = receipt.get('previous_receipt_sha256')
    need('previous_receipt_sha256' in receipt and
         (previous is None if index == 1 else _is_pin(previous)),
         'REHEARSAL_PREDECESSOR_LINK')


def verify_warehouse_attestations(before, before_pin, after, after_pin, *,
                                  integration_run_id, source_identity):
    """Compare independently supplied attestations without opening the Warehouse."""
    need(type(source_identity) is str and bool(source_identity.strip())
         and type(integration_run_id) is str and bool(integration_run_id.strip()),
         'REHEARSAL_WAREHOUSE_SCOPE')
    for attestation, pin, phase in ((before, before_pin, 'BEFORE'), (after, after_pin, 'AFTER')):
        _verify_pin(attestation, pin)
        need(type(attestation) is dict
             and attestation.get('schema') == 'aql.rehearsal.warehouse-attestation.v1'
             and attestation.get('integration_run_id') == integration_run_id
             and attestation.get('source_identity') == source_identity
             and attestation.get('phase') == phase
             and _is_pin(attestation.get('inventory_sha256'))
             and _is_pin(attestation.get('inventory_scope_sha256')),
             'REHEARSAL_WAREHOUSE_ATTESTATION')
    need(before['inventory_scope_sha256'] == after['inventory_scope_sha256'],
         'REHEARSAL_WAREHOUSE_SCOPE')
    need(before['inventory_sha256'] == after['inventory_sha256'], 'REHEARSAL_WAREHOUSE_CHANGED')


def verify_snapshot(snapshot, snapshot_pin, manifest, manifest_pin, *,
                    source_identity, start_ms, end_ms):
    """Verify already-read snapshot bytes against the independent export manifest.

    The environment stage must first confine and resolve the snapshot path in
    the approved isolated root. This function accepts bytes only and has no
    Warehouse path or fallback.
    """
    _verify_pin(manifest, manifest_pin)
    need(type(snapshot) is bytes and _is_pin(snapshot_pin) and seal(snapshot) == snapshot_pin,
         'REHEARSAL_SNAPSHOT_MISSING_OR_CHANGED')
    need(type(start_ms) is int and type(end_ms) is int
         and 0 <= start_ms < end_ms < HOLDOUT_START_MS
         and end_ms - start_ms == 30 * 86_400_000 and start_ms % 86_400_000 == 0
         and type(source_identity) is str and bool(source_identity.strip())
         and type(manifest) is dict and manifest.get('schema') == 'aql.rehearsal.snapshot-export.v1'
         and manifest.get('symbol') == 'BTCUSDT' and manifest.get('interval') == '15m'
         and manifest.get('source_identity') == source_identity
         and manifest.get('snapshot_sha256') == snapshot_pin
         and manifest.get('start_ms') == start_ms and manifest.get('end_ms') == end_ms
         and _is_pin(manifest.get('gap_ledger_sha256')), 'REHEARSAL_SNAPSHOT_SCOPE')
