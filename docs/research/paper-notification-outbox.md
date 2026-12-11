# Paper research notification outbox

Render a local sealed Paper run report from an existing checkout on E:.

```powershell
python -B E:\ATLAS\super-kumo-v8\tools\atlas_paper_outbox.py --summary E:\ATLAS\reports\btc-paper-run.json
```

The command writes message files under `E:\ATLAS\outbox`. A sealed run report produces a run-summary message and a message for each embedded event. Use `--journal E:\ATLAS\Paper\btc-paper-position-events.jsonl` to format a local Paper journal without a report. Both inputs may be supplied together. Identical event IDs and bodies deduplicate. Inputs are read-only. Both input and output paths must be local absolute paths on E: outside the warehouse, and inputs cannot be in the outbox. No owner PC run was performed.

The producer replays the existing durable journal contract, validates the sealed retrospective Paper report and checks all event and receipt times against the existing Holdout. The journal and report hashes are integrity checks, not custody attestations. An `opened` journal event is a simulated state transition and may be a watch event. It does not imply a fill or any exchange position. Raw journal reasons, prices, internal position IDs and underlying report content are excluded from the notification files.

Each UTF-8 file is named `<message_id>.json` and contains one canonical `aql.atlas.paper-outbox-message.v1` document. The stable `message_id` identifies the simulated journal event or run. `message_sha256` seals the remaining document fields. Re-running the same input leaves completed files byte-identical. A content conflict for an existing ID fails closed. Create-only publication fsyncs the staged file, links the final name and syncs the directory where supported. Windows directory durability is degraded. Restart can remove an abandoned notification scratch file and reuse completed messages. The outbox is a simulation artifact with `orders=0`, `trading_authority=NONE` and `delivery=OFFLINE_ONLY`.

## Future Telegram adapter contract

A future, separately reviewed opt-in adapter would consume only finalized `<message_id>.json` files. It would verify the version, filename, canonical message hash, Holdout scope and fixed offline simulation classification before rendering whitelisted summary fields as plain text. It would leave the source file immutable and record delivery or rejection in a separate ledger keyed by message ID. Replays must not duplicate delivery. An ambiguous remote outcome must remain ambiguous pending operator review. The adapter would need an independently approved destination, explicit operator consent and a defined rate-limit policy.

There is no Telegram adapter, transport, authentication, delivery scheduler or network path in this change. Notification files cannot authorize a trade or indicate that a notification was sent.
