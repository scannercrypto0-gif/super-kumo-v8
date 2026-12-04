"""Synthetic-only connection between admission, registered strategy and Paper journal."""

from dataclasses import replace

from aql.observation.contracts import digest
from research_wp_r0.indicator_library_v2 import IndicatorRegistryV2
from research_wp_r0.strategy_definition import StrategyDefinition
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_paper_runner import _registered
from tools.scanner_strategy_f.research_e2e_diagnostic import _eval_strategy

from aql.observation.paper_lifecycle import apply_synthetic
from aql.observation.position_journal import DurablePositionJournal


def apply_fixture(job, *, start_ms, evidence_class, observation, read_bars, holding_ms, max_age_ms):
    """No real observation class or historical read path is admitted."""
    if (evidence_class != 'SYNTHETIC_TEST' or type(start_ms) is not int
            or not 0 <= start_ms <= observation.closed_ms <= observation.received_ms < HOLDOUT_START_MS):
        raise ValueError('FORWARD_FIXTURE_ADMISSION')
    receipt, output, _ = _registered(job)
    reference = job['definition']
    definition = StrategyDefinition(reference['definition'], registry=IndicatorRegistryV2())
    if definition.digest != reference['digest'] or definition.digest != receipt['strategy_sha256']:
        raise ValueError('FORWARD_FIXTURE_STRATEGY_SCOPE')

    signal = None
    if observation.price is not None and observation.clock_ok:
        bars = read_bars()
        if (not bars or bars[-1]['bar_close_ms'] != observation.closed_ms
                or any(not start_ms <= row['bar_open_ms'] <= row['bar_close_ms'] <= observation.closed_ms
                       for row in bars)):
            raise ValueError('FORWARD_FIXTURE_BAR_SCOPE')
        if observation.symbol != 'BTCUSDT':
            raise ValueError('FORWARD_FIXTURE_SYMBOL_SCOPE')
        evidence = digest(dict(symbol='BTCUSDT', bars=bars, closed_ms=observation.closed_ms,
                               received_ms=observation.received_ms))
        observation = replace(observation, price=str(bars[-1]['close']), custody_sha256=evidence)
        signal = _eval_strategy(definition, bars)[-1][1]
    else:
        observation = replace(observation, price=None)

    return apply_synthetic(DurablePositionJournal(output / 'forward-synthetic-events.jsonl'),
                           observation, strategy_sha256=definition.digest, symbol='BTCUSDT',
                           holding_ms=holding_ms, max_age_ms=max_age_ms,
                           decide=lambda _: signal == 'ENTRY_SIGNAL',
                           exit_decision=lambda _: signal == 'EXIT_SIGNAL')
