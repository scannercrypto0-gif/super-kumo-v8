# #347 | First automatic owner-host close

## Source decision and scope

Coordinator-reported authorization at 10:28 covers Binance Spot public market data for automated BTCUSDT 15m research in an isolated forward data partition, Secretary WAIT and zero orders. It grants neither merge nor host execution. The [source policy draft](forward-first-close-policy-draft.json) records the proposed UTC start 2026-12-01 00:00 and earliest close 03:45 after 225 consecutive commit-witnessed one-minute rows. All 15 projected bars are forward observations, including the seven initial context bars. Historical Holdout remains at the existing 2026-11-23 00:00 UTC boundary. The proof is distinct approved source/dataset identity, roots and native receipt window at or after the new timestamp, with the four historical context fields explicitly null. The draft is a decision record, not a runnable policy.

Draft byte SHA-256 `8786c6f327d192c1d4c8e971ba863da9d6c65de33de4950ac930553c6a809f43`.

**Minimum release chain.** Protect and review the final #347 head, stage the checked-out code and pinned dependencies, bind the real isolated forward feed, provision an independently pinned one-close runtime policy, wait for the selected close, publish the bounded detached snapshot, analyze it against the pinned strategy, persist Factory/Lab then Secretary WAIT, and verify both databases against the dispatch receipt. No account, orders or scheduler installation.

**Unverified technical prerequisite.** The real Windows source admitted by the policy must yield 225 contiguous rows with the expected producer identity and commit witnesses available by the selected cutoff. A successful historical run or the older db677a30 observation does not supply these forward attestations. See [snapshot gate](../../tools/realtime_market_feed/close_snapshot.py) and [original-input analyzer](../../tools/realtime_market_feed/forward_research.py). There is no independently pinned runnable policy or witnessed eligible source from the host on this handoff. No real source run is claimed.

## Windows package (prepared; do not execute without owner approval)

Use a clean released checkout bearing the exact separately approved commit. Windows needs Python 3.12, Git, the public feed already writing to the approved dedicated source root, and the pinned dependencies. Dependency pins are baseline `eb49308d61ffdfc24ed5032df2cb541f37c48bfe`, Warehouse `ae60b3e367241fec14753ac78e08147603b7af84`, and the baseline's `stage_dependencies.py --fetch` verified output. Use a new empty isolated staging/output area and a writable scratch path under the Windows temp directory. Staging, output and source directories must be disjoint. No data-source setup or task installation is done by the launcher.

The separate executable policy has schema `aql.forward.close-pilot-policy.v1`. Bind its `source_database`, `staging_root`, `job.output_root` and `job.research_database` to the host, include the approved source-rights and custody references and a fixed expiry, and supply the pinned baseline, Warehouse and dependency roots. Set `forward_partition.dataset_id` to the approved isolated ID and `earliest_open_ms` to the approved UTC start. Set `analysis.start_ms` to the approved first window start, `bar_count` to 15, bind the analyzer config to that window with its canonical hash and pin the deployed producer bytes. Keep `context_file`, `context_sha256`, `context_registry_sha256`, `context_end_ms` null and retain the existing `holdout_start_ms`. The policy's byte SHA-256 must be supplied independently of the file delivered to the launcher. Do not use the draft itself as an executable policy.

```powershell
& .\tools\RUN-FORWARD-FIRST-CLOSE-VERIFIED.ps1 -Policy $env:ATLAS_FIRST_CLOSE_POLICY -PolicySha256 $env:ATLAS_FIRST_CLOSE_POLICY_SHA256 -ExpectedCommit $env:ATLAS_FIRST_CLOSE_RELEASE_SHA
```

Supply the three variables from the approved release and host handoff. Only run this when the fixed close is still ahead and the attempt at close +25 seconds falls within the next scheduler tick. No continuous switch. The underlying fixed-close gate refuses substitution after the specified close has been missed. Stop on pin/path/custody mismatch, expired scope, stale/missing/future minutes, gaps/conflicts, shutdown/error, or any readback mismatch. Never widen the window or repair the outcome retroactively.

Only `FORWARD_FIRST_CLOSE_VERIFIED` is success. It returns the exact slot, Factory package and dispatch and Secretary digests, state `WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW`, `orders=0` and `trading_authority=NONE`. The wrapper reads back the isolated Secretary database and validates its sealed receipt, then checks the sealed Factory package, Lab/source/analysis links, and exact dispatch pin. Preserve the original dispatch and isolated result files. MCP freshness is not evidence for this acceptance.

## Separately tracked incident items

- **016 HTTP 400:** a gap or late constituent in the selected forward window blocks that close. A known HTTP 400 outside the window does not. A REST-filled minute without the required WebSocket commit witness does not qualify this pilot. Track original provider response/root cause separately.
- **016 WAL/SHM drift at final shutdown:** blocks certification of the 016 final-source bundle. First-close acceptance uses a bounded, SHA-pinned detached snapshot and native readback and does not require a 24-hour shutdown. Any drift in that detached snapshot remains a hard stop.
- **MCP/report-only monitor:** outside this acceptance and handled separately in the repair-review chat. Use source/dispatch/Factory/Secretary receipts.

## Owner decision text

1. **Merge only.** “I authorize the normal protected merge of PR #347 at the exact reviewed head recorded in this handoff's PR comment, only after required CI and independent approval. No Windows activation, Holdout access, accounts or orders.”
2. **Run once only.** “I authorize running the verified first-close command once on my approved clean Windows checkout, against the exact independently pinned forward policy and isolated BTCUSDT market-data source, for the single specified eligible 15-minute close, with Secretary WAIT and zero orders. Stop on any mismatch. No continuous service activation, Holdout access or account access.”

## Evidence split

Code baseline before this handoff: `3ba60af30cbd4046623d858cef235ce6f072369a`. The exact new head and its independent CI readback are recorded in the PR delivery comment to avoid a self-referential file hash.

**Generated data:** baseline local offline suite 99 PASS. Forward tests exercise real SQLite, native Factory/Lab and Secretary from generated market rows. No live provider traffic or host operation occurred. Local tests for the added readback and its tamper refusal are reported in the delivery comment.

**GitHub checks on the code baseline:**

| Check | Result |
|---|---|
| [ATLAS Queue 1 native WAIT](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804782) | SUCCESS |
| [ATLAS 017 retrospective warehouse seam](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372805157) | SUCCESS |
| [G1 Integrity 58-59 Focused Acceptance](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372805085) | SUCCESS |
| [Core C4–C6 Discoverer seam (#273)](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804980) | SUCCESS |
| [SF Integrity Stage Gate](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804774) | SUCCESS |
| [Operational019 isolated native continuity](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804987) | SUCCESS |
| [G1 WP01–WP04 Tests](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804916) | SUCCESS |
| [SF-RESEARCH-INT-01 Contracts](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804904) | SUCCESS |
| [ATLAS Queue 2 synthetic DEV](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804956) | SUCCESS |
| [ATLAS 018 detached research tick](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372805038) | SUCCESS |
| [Operational016 report-only monitor](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804817) | SUCCESS |
| [Integrated merge candidate acceptance](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372805071) | SUCCESS |
| [Realtime feed offline tests](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46372804848) | SUCCESS |

**Owner live evidence:** previously supplied 016 observation is owner-host evidence for the earlier 24-hour session only, with an open minute and final-source evidence blocked. It is not a #347 first-close receipt. No host run, publication, merge or account access was performed for this handoff.
