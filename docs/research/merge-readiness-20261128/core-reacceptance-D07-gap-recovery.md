# D07 Core byte reacceptance

On 2 December 2026 at 15:54, the owner approved option B over WhatsApp for the reacceptance of `src/aql/recovery/gap_recovery.py` only. AUDIT round 27 assessed the proposal as **ACCEPTABLE** subject to its stated conditions.

- Candidate head `2ab757862aea546a399c3896f712c5847ae78d0a`
- Base main `2cc63e0d82911f5b5d6b64f79b9cea5725697e3d`
- Historical `accepted_core_head` `1d1dfe913455d043c4269891e2e713b1e57ffc97` remains unchanged. The new fingerprint identifies the reaccepted candidate bytes. It makes no claim that those bytes were present at the historical head.

| Identity | Historical pin | Reaccepted candidate |
| --- | --- | --- |
| SHA-256 | `af384bccd6b6bda4229a5b29af2d7be90eea4765b809594fc340ad942df4af58` | `5c802f07d4e81725196135082e76f8d24c96718a7196a08a31839ecc40b6644f` |
| Git blob | `31b212c114be301b2a5e8797ad78496e8ce4c5ac` | `6876b245ffc1be043a3f5df4e24b994af331c86c` |

The cumulative recovery changes use a grid origin for weekly alignment and stop the request loop at `cursor < aligned_end`. Pagination advances from the largest usable opening timestamp at or past the cursor. Per-row checks contain malformed rows and leave any missing expected openings in the recovery report. `_keep_recovered_bar` treats identical payloads as duplicates and raises `ContentConflictError` for differing payloads. Recovery removes that opening from the accepted rows, records it in `conflicted_opens`, and continues processing other rows. The conflicted opening appears as a gap.
