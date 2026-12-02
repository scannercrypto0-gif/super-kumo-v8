"""Report witnessed source progress from the owner's new pilot database, read-only."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("date", choices=("2026-11-30", "2026-12-01", "2026-12-02"))
    args = parser.parse_args()
    suffix = args.date.replace("-", "") + ("-1030" if args.date == "2026-11-30" else "")
    if args.root.name != f"ForwardFirstClose-{suffix}":
        parser.error("FIRST_CLOSE_ROOT_SLOT_MISMATCH")
    time_utc = "T10:30:00" if args.date == "2026-11-30" else "T00:00:00"
    start = int(datetime.fromisoformat(args.date + time_utc).replace(tzinfo=timezone.utc).timestamp() * 1000)
    end = start + 13_500_000
    path = (args.root / "source" / "market-feed.sqlite").resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        run = db.execute("""
            SELECT run_id, started_ms, stopped_ms, producer_code_sha256
            FROM service_run ORDER BY started_ms DESC LIMIT 1
        """).fetchone()
        if run is None:
            parser.error("FORWARD_SOURCE_RUN_MISSING")
        events = db.execute("""
            SELECT kind, at_ms, detail FROM service_event
            WHERE run_id=? AND kind IN ('SERVICE_START','CONNECTED','DISCONNECTED','SERVICE_STOP')
            ORDER BY id
        """, (run["run_id"],)).fetchall()
        witnesses = db.execute("""
            SELECT open_ms, commit_return_observed_at_ms, lineage_sha256
            FROM final_bar_commit_witness
            WHERE symbol='BTCUSDT' AND interval='1m' AND run_id=? AND open_ms>=? AND open_ms<?
            ORDER BY open_ms
        """, (run["run_id"], start, end)).fetchall()
        open_gaps = db.execute("""
            SELECT count(*) FROM open_gap
            WHERE symbol='BTCUSDT' AND interval='1m' AND status='OPEN' AND start_ms<? AND end_ms>?
        """, (end, start)).fetchone()[0]
        opens = [row["open_ms"] for row in witnesses]
        expected = list(range(start, end, 60000))
        print(json.dumps(dict(run=dict(run), events=[dict(event) for event in events],
                              witness_count=len(witnesses),
                              first_witness=dict(witnesses[0]) if witnesses else None,
                              contiguous_from_start=opens == expected[:len(opens)],
                              full_window=opens == expected,
                              open_gaps=open_gaps), sort_keys=True))


if __name__ == "__main__":
    main()
