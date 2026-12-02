# Storage characterization

The synthetic flow is market bar → durable journal → operational store. Replay reuses the journal after interrupted persistence. `test_g1_wp01.py` exercises the crash, replay, duplicate and partial-write paths. `test_g2_hardening_journal.py` covers journal identity and corruption. The derived authority projection is a separate store from the market-bar upsert.

Warehouse ZIP and shard validation belong to `src/aql/warehouse/engine.py`. File confinement and immutable publication belong to `src/aql/warehouse/storage.py`. The sandbox Postgres adapter and migrations are distinct from both. The new tests measure the resulting synthetic object length and verify the byte hash, scratch recovery, conflict rejection, and confinement. Actual WAL growth, backup size and elapsed recovery remain NOT_TESTED.

Proposed retention classes for Aziz: preserve original source, signatures, journals, attempt logs and published evidence. Separate reproducible caches and interrupted scratch files. Measure peak main DB plus WAL, backups, warehouse rebuild space and restore time on disposable fixtures before deciding retention durations. No pruning or original-data run is authorized.
