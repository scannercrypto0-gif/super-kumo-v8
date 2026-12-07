# BTC market-state research

Run the launcher from the repository on E:. The following command explicitly opts into public FRED capture before building an offline trade report.

```powershell
E:\ATLAS\super-kumo-v8\tools\run_btc_market_state.ps1 -ExpectedHead $env:ATLAS_SATURDAY_HEAD -PythonSha256 $env:ATLAS_SATURDAY_PYTHON_SHA256 -CapturePublicFred -Start 2023-04-01 -End 2023-10-01 -Trades E:\ATLAS\reports\btc_backtest_1\btc-research-backtest.json -Report E:\ATLAS\reports\btc_market_state.json -SnapshotOut E:\ATLAS\reports\btc_market_snapshots.json
```

The capture end date is exclusive. To capture without a report, omit the trade, report and snapshot arguments. For the default offline report mode, omit `-CapturePublicFred` and both dates. The launcher uses the separate `btc_market_capture.py --capture-public-fred` command for the network step. The report runner, backtest, paper runner and tests do not import that command. Both Python CLIs enforce E: directly. They refuse warehouse paths and require report outputs outside the capture store.

## Sources and availability

The downloader uses the public FRED graph CSV route over HTTPS without credentials, accounts, a proxy or redirects. Only the following exact daily series are admitted.

| Snapshot field | Series and meaning |
|---|---|
| `dollar_index` | [DTWEXBGS](https://fred.stlouisfed.org/series/DTWEXBGS), nominal broad U.S. dollar index |
| `us_policy_rate` | [DFEDTARU](https://fred.stlouisfed.org/series/DFEDTARU), upper bound of the federal funds target range in percent |
| `us_equity_index` | [SP500](https://fred.stlouisfed.org/series/SP500), S&P 500 daily closing index level |

A point from any other source, series, field or observation day fails validation. Conflicting captures with the same field, observation time and availability time are rejected before choosing the latest capture. The paper runner uses the same snapshot contract to check source admission, availability, observation context and the seal. Gold, BTC dominance, BTC realized price, gold/silver ratio and the news flag are explicitly `UNAVAILABLE` because this contract admits no verified keyless source for those fields. Absence of news data does not imply a false news flag. The snapshot includes the existing observation context keys and reuses the existing BTC dominance slot.

Each source observation records its nominal observation date, source URI, ingestion clock and first usable time. The FRED CSV does not establish an observation's exact historical publication time, so publication is null and availability is no earlier than the completed capture. A download today cannot retroactively enrich a decision in 2023. Those old decisions stay missing unless there are qualifying earlier captures. This is an availability rule, not a certification of historical FRED vintages. The capture path does not fetch dates in the sealed Holdout. The trade report also refuses any input window or trade that reaches into Holdout.

## Resume and metrics

Each date and series is an independent chunk in the MacroStore. The tool limits request starts to one per second, bounds responses and retries transient network errors with exponential backoff. It fsyncs each scratch file before publishing a completed chunk, then fsyncs directory changes on supported systems. Directory durability is **DEGRADED** on Windows because the directory fsync primitive is unavailable there. Resume holds a MacroStore capture lock while removing abandoned capture scratch files from known field directories. It verifies the CSV SHA-256 and capture hash before reusing a published chunk. A chunk left unpublished is retrieved again. Completed chunks and unrelated files are preserved. The capture summary reports the count of removed scratch files and directory durability. These are local integrity digests, not publisher-issued checksums. A corrupt chunk causes a hard failure. No historical data is synthesized from remembered values.

Version 1 groups trades by the direction of the latest two available U.S. equity and broad dollar observations. Missing comparisons are labelled `UNKNOWN`. Each trade uses the snapshot at its entry signal close. The optional list contains sealed snapshots for those decision times. State net return compounds in-state closed trade returns and drawdown is computed at those trade closes. The minimum sample is 20 trades per state. A group below that threshold is labelled through `minimum_sample_met=false`. These are retrospective diagnostic metrics and provide no trading authority, orders or promotion.

Local tests use generated fixtures and injected bytes. Interruption tests exit a subprocess before publication and immediately after linking a complete chunk, then verify cleanup and resume. These tests cover process death, not power loss or hardware durability. The tests never import the network capture command or make publisher calls. The owner's Windows execution, live endpoint responses and archived vintage coverage remain unverified.
