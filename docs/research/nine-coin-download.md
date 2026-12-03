# Saturday nine-coin warehouse

Run from the repository on E:. These commands use the existing per-symbol
warehouse and its checkpoints. Stop on any `STOP` line. Repeat the same
interrupted command to resume from verified receipts.

| Step | PowerShell command | Expected output and meaning |
| --- | --- | --- |
| Record the scoped references | `E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-AUTH.ps1 -AttestOwnerReferences` | `PASS authority`. The owner attests the exact references before the runner validates the schema. The immutable record is on E: outside the repo. |
| ETH trial | `E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1 -TrialOnly -ArchiveLimit 1` | `PASS ETHUSDT`, then `PASS nine report`. One bounded run has verified data and no reported integrity gaps or failures. No other symbol is accessed. |
| Full ETH history | `E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1 -Symbols ETHUSDT` | `PASS ETHUSDT` requires complete, gap-free history to the published tail. The existing September ETH case can stop this step while its owner decision is pending. |
| Remaining eight | `E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1 -Continue` | One `PASS <symbol>` per completed symbol, then `PASS nine report`. Verified evidence for both the ETH trial and full eligible ETH history must already exist. Any failure stops before the next symbol. |
| Inspect without downloading | `E:\ATLAS\super-kumo-v8\tools\ATLAS-WAREHOUSE-NINE.ps1 -Mode Report` | `PASS nine report`. The summary includes observed coverage, gaps, duplicates, quarantine and capacity for each symbol. |

Reports are content-addressed under `E:\ATLAS\reports`. The existing policy
sets a 150 GB per-symbol cap and a 50 GB free-space reserve. A total cannot be
estimated offline without a complete current publisher listing for all nine. Only archives whose exclusive end is at or before Holdout 1795392000000 are eligible.
Stored ZIPs pass the publisher checksum and the existing strict parser.
Interrupted transport is recorded and retriable. Integrity quarantine and
gaps stop the run and block retry while retained. The existing BTC shared lock must already exist. The nine-coin runner takes that lock without creating it.

The current shared discovery path queries a separate Amazon hostname. This
tool uses only the authorized HTTPS host `data.binance.vision`, including
listing attempts, without redirects or proxy discovery. If that host does
not supply a compatible XML listing, the tool stops before downloading a ZIP.
Same-host listing support and Windows operation were not verified on the
owner's machine. No other network permission is implied.
