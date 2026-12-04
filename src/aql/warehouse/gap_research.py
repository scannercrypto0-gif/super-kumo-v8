"""Read verified contiguous sections and compute independent causal EMA signals."""

from dataclasses import asdict

from research_wp_r0.ema_first_backtest import ema_crossover_decisions

from .engine import DAY
from .gap_registry import MINUTE, read, request_window, window
from .registry import snapshot
from .storage import need


def research_sections(store, start, end, *, cutoff_ms):
    """Bounded research read with a mandatory ledger and no gaps in each section."""
    request_window(start, end)
    need(type(cutoff_ms) is int and end <= cutoff_ms
         and (end - start) // MINUTE <= 10080, 'GAP_RESEARCH_WINDOW_BOUND')
    from .symbols import DEFAULT_SYMBOL
    btc = store.symbol == DEFAULT_SYMBOL
    ledger = read(store)
    coverage = window(ledger, start, end)
    native_pin = None if btc else snapshot(store)['snapshot_sha256']
    rows = {}
    for day in range(start // DAY * DAY, end, DAY):
        for row in store._existing(day):
            opened = row['open_ms']
            if start <= opened < end:
                need(row['available_at_ms'] <= cutoff_ms and opened not in rows,
                     'GAP_RESEARCH_NATIVE_ROW_SCOPE')
                rows[opened] = row
    sections = []
    for section in ledger['sections']:
        left, right = max(start, section['start_ms']), min(end, section['end_ms'])
        if section['status'] == 'STORED' and left < right:
            bars = []
            for opened in range(left, right, MINUTE):
                need(opened in rows, 'GAP_RESEARCH_ROW_CENSUS')
                bars.append(rows.pop(opened))
            sections.append(dict(start_ms=left, end_ms=right, bars=bars))
    need(not rows, 'GAP_RESEARCH_ROW_CENSUS')
    need(read(store)['gap_registry_sha256'] == coverage['gap_registry_sha256']
         and (btc or snapshot(store)['snapshot_sha256'] == native_pin),
         'GAP_REGISTRY_CHANGED')
    need(sum(len(section['bars']) for section in sections) + coverage['missing_candles'] + coverage['pending_candles']
         == (end-start)//MINUTE, 'GAP_RESEARCH_ROW_CENSUS')
    return dict(coverage=coverage, sections=sections, orders=0, trading_authority='NONE')


def ema_sections(store, start, end, *, cutoff_ms, fast=8, slow=21):
    """Reset EMA at every section. A decision never schedules a fill across a gap."""
    need(type(fast) is int and type(slow) is int and 1 <= fast < slow, 'GAP_RESEARCH_EMA_PARAMETERS')
    result = research_sections(store, start, end, cutoff_ms=cutoff_ms)
    for section in result['sections']:
        rows = section['bars']
        bars = [(row['open_ms'], row['open_ms'] + MINUTE - 1,
                 *(float(row[field]) for field in ('o', 'h', 'l', 'c', 'v'))) for row in rows]
        decisions = ()
        if len(bars) > slow:
            decisions = ema_crossover_decisions(bars, fast=fast, slow=slow, interval_ms=MINUTE)
        section['decisions'] = [asdict(decision) for decision in decisions
                                if decision.decision_cutoff_ms < section['end_ms']]
        section['warmup_candles'] = min(slow, len(bars))
    return result
