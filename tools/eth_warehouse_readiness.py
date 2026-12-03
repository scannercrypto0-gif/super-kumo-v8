"""Offline ETHUSDT warehouse capacity plan and optional retained archive check."""

import argparse
import json
from pathlib import Path, PureWindowsPath
import re
import sys

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    repo = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(repo / 'src'), str(repo)]

from aql.research_warehouse_plan import DEFAULT_ROOT, plan_warehouse
from aql.warehouse.engine import HistoricalWarehouse, parse_archive
from aql.warehouse.source import MAX_ZIP, archive_window
from aql.warehouse.storage import need, safe, seal
from tools.atlas_holdout import HOLDOUT_START_MS

SYMBOL = 'ETHUSDT'


def readiness(store):
    need(store.symbol == SYMBOL, 'ETH_READINESS_SYMBOL')
    capacity = plan_warehouse(store.base_root, cap_bytes=store.cap, reserve_bytes=store.reserve)
    used = store.used()
    capacity['new_data_budget_bytes'] = min(max(0, store.cap - used),
                                             capacity['new_data_budget_bytes'])
    capacity['status'] = 'READY' if capacity['new_data_budget_bytes'] else 'STOP_CAPACITY'
    return dict(status='ETH_OFFLINE_PLAN' if capacity['new_data_budget_bytes'] else 'STOP_CAPACITY',
                symbol=SYMBOL, interval='1m', warehouse_root=str(store.root), used_bytes=used,
                capacity=capacity, downloads=0, orders=0, trading_authority='NONE',
                checkpoint='Existing warehouse runner validates sealed catalog progress',
                archive_transport='Existing VisionHTTP supports checked Range continuation; '
                                  'backfill resume discards incomplete ZIP scratch by policy',
                ETH_DECISION='PENDING')


def verify_retained(archive_id, archive, checksum):
    start, end = archive_window(archive_id, symbol=SYMBOL)
    need(end <= HOLDOUT_START_MS, 'ETH_READINESS_HOLDOUT')
    archive, checksum = safe(archive), safe(checksum)
    need(archive.name == archive_id.rsplit('/', 1)[1]
         and checksum.name == archive.name + '.CHECKSUM', 'ETH_READINESS_FILE_IDENTITY')
    need(0 < archive.stat().st_size <= MAX_ZIP and 0 < checksum.stat().st_size <= 512,
         'ETH_READINESS_INPUT_BOUND')
    raw, manifest = archive.read_bytes(), checksum.read_bytes()
    rows, _ = parse_archive(raw, manifest, archive_id, end, symbol=SYMBOL)
    opened = [row['open_ms'] for row in rows]
    need(all(right == left + 60_000 for left, right in zip(opened, opened[1:])),
         'ETH_READINESS_INTERNAL_GAP')
    complete = opened[0] == start and opened[-1] + 60_000 == end
    return dict(status='COMPLETE_ARCHIVE' if complete else 'STOP_ARCHIVE_BOUNDARY',
                archive=archive_id, sha256=seal(raw), rows=len(rows),
                first_open_ms=opened[0], last_open_ms=opened[-1],
                missing_prefix_minutes=(opened[0]-start)//60_000,
                missing_suffix_minutes=(end-opened[-1])//60_000-1)


def owner_windows_path(value):
    win = PureWindowsPath(value)
    need(win.is_absolute() and win.is_relative_to(PureWindowsPath('E:/ATLAS'))
         and not any(part == '..' or part.endswith(('.', ' ')) or ':' in part
                     or re.search(r'~[0-9]+(?:\.|$)', part) for part in win.parts[1:]),
         'ETH_READINESS_OWNER_E_PATH')
    return win


def owner_path(value):
    win = owner_windows_path(value)
    need(sys.platform == 'win32', 'ETH_READINESS_OWNER_E_PATH')
    path = safe(value)
    need(owner_windows_path(path.resolve(strict=False)) == win, 'ETH_READINESS_OWNER_E_PATH')
    return path


def exit_status(report):
    return 0 if report['status'] == 'ETH_OFFLINE_PLAN' else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--archive-id')
    parser.add_argument('--zip', type=Path)
    parser.add_argument('--checksum', type=Path)
    args = parser.parse_args()
    need(all(value is None for value in (args.archive_id, args.zip, args.checksum))
         or all(value is not None for value in (args.archive_id, args.zip, args.checksum)),
         'ETH_READINESS_ALL_ARCHIVE_ARGUMENTS')

    def deny_socket(event, _):
        if event.startswith('socket.'):
            raise RuntimeError('ETH_READINESS_SOCKET_DENIED')

    sys.addaudithook(deny_socket)
    try:
        report = readiness(HistoricalWarehouse(owner_path(args.root), symbol=SYMBOL))
        if args.archive_id is not None:
            retained = verify_retained(args.archive_id, owner_path(args.zip), owner_path(args.checksum))
            report['retained_archive'] = retained
            if report['status'] == 'ETH_OFFLINE_PLAN' and retained['status'] != 'COMPLETE_ARCHIVE':
                report['status'] = retained['status']
    except (OSError, ValueError) as exc:
        report = dict(status='STOP_READINESS', reason=str(exc), ETH_DECISION='PENDING')
    print(json.dumps(report, sort_keys=True, indent=2))
    return exit_status(report)


if __name__ == '__main__':
    raise SystemExit(main())
