"""Offline, segmented EMA research on an E: warehouse."""

import argparse
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.warehouse.engine import HistoricalWarehouse
from aql.warehouse.gap_research import ema_sections
from aql.warehouse.research_inventory import deny_socket, owner_path
from aql.warehouse.symbols import SPOT_SYMBOLS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--symbol', required=True, choices=sorted(SPOT_SYMBOLS))
    parser.add_argument('--start-ms', required=True, type=int)
    parser.add_argument('--end-ms', required=True, type=int)
    parser.add_argument('--cutoff-ms', required=True, type=int)
    args = parser.parse_args()
    sys.addaudithook(deny_socket)
    warehouse = HistoricalWarehouse(owner_path(args.root), symbol=args.symbol)
    report = ema_sections(warehouse, args.start_ms, args.end_ms, cutoff_ms=args.cutoff_ms)
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == '__main__':
    main()
