"""Generate readiness inputs from an internally generated frozen-plan replay."""

import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.warehouse.research_inventory import deny_socket
from aql.warehouse.storage import canonical, seal
from tools.btc_frozen_plan import DAY, compare_bars, freeze
from tools.pit_oos_readiness.qualification import paired_lab, paired_uncertainty


def rehearsal():
    plan = freeze(evaluation=('2023-06-04', '2023-06-06'))
    start, end = plan['windows']['evaluation']
    bars = []
    for index, opened in enumerate(range(start, end, 60_000)):
        price = 20 if index % 60 < 30 else 30
        bars.append((opened, opened + 59_999, price, price, price, price, 1))
    paired_result = compare_bars(plan, bars)
    plan_pin = seal(canonical(plan))
    protocol = dict(
        baseline_sha256=seal(canonical(plan['base'])),
        times=dict(step_ms=DAY, validation_end_ms=end - DAY, embargo_ms=3 * DAY,
                   oos_start_ms=end + 3 * DAY, oos_end_ms=end + 4 * DAY),
    )
    scanner = dict(
        protocol_sha256=plan_pin, strategy_sha256=seal(canonical(plan['shadow'])),
        source_sha256=paired_result['input_sha256'],
        decisions=[dict(state='UNKNOWN', ack=dict(commit_return_observed_at_ms=slot - 1))
                   for slot, _, _ in paired_result['slots']],
    )
    native = paired_lab(protocol, scanner)
    statistics = paired_uncertainty([[base, shadow] for _, base, shadow in paired_result['slots']],
                                    **plan['uncertainty'])
    report = dict(
        schema='aql.btc.qualification-rehearsal.v1', scope='SYNTHETIC_TESTED',
        scientific_verdict='REAL_PIT_OOS_BLOCKED', promotion=False,
        orders=0, trading_authority='NONE', plan_sha256=plan_pin,
        frozen_pair_result=paired_result, paired_lab=native, statistical_input_result=statistics,
        missing_real_evidence=[
            'Independent owner trust approval pinned out of band',
            'Independent Audit approval of the exact strategy, plan and prospective cohort',
            'Real prospective PIT/OOS evidence with timing, custody and Factory result lineage',
            'Separate owner authorization for the exact qualified Paper registration',
        ],
    )
    return dict(report, rehearsal_sha256=seal(canonical(report)))


def main():
    if len(sys.argv) != 1:
        raise SystemExit('This rehearsal only accepts its internally generated inputs.')
    sys.addaudithook(deny_socket)
    print(json.dumps(rehearsal(), sort_keys=True, allow_nan=False))


if __name__ == '__main__':
    main()
