# Continuous WebSocket clock and retained Daily checks

The project owner issues the scope and delegates stop authority. Keep the actual decisions in the owner record. The independently pinned grant records their references in `owner_reference` and `stop_authority_reference`. A file or a reference string by itself confers no authority.

Before starting or renewing an approved scope, take an independent system-clock measurement. On Windows the authorized operator can supply a qualified `w32tm` stripchart measurement from the approved time source. An approved independent time comparison can also be injected. The supervisor and collector do not fetch time over the network. Keep the raw time-source evidence with the owner's record.

Encode the measurement as JSON with these exact fields.

| Field | Value |
| --- | --- |
| `schema` | `aql.continuous-clock-measurement.v1` |
| `method` | `W32TM_STRIPCHART` or `INJECTED_INDEPENDENT_TIME_REFERENCE` |
| `measured_ms` | Measurement time in UTC epoch milliseconds |
| `offset_us` | Signed time offset in integer microseconds |

Place the measurement in the approved controls root and bind its path and exact SHA-256 as `clock_measurement` and `clock_measurement_sha256` in the grant. Set `continuity_root` to a preexisting output directory disjoint from inputs, producer, staging, scratch and the research output. Independently pin the full new grant. The sample must be at most 60 seconds old at arming or renewal and the absolute offset must be strictly below 10,000 µs. A missing, stale or out-of-range measurement blocks activation. The supervisor retains the measured offset and sample pin in a separate immutable clock receipt. Every renewal needs its own measurement and exact previous-grant pin. Stop when the clock is out of bounds and obtain a new measurement after the operator addresses it.

The rolling close monitor checks the 225 finalized minute identities for the selected close. A finalized row with no commit witness produces a `FINAL_BAR_COMMIT_WITNESS_MISSING` continuity event and refuses the close. The event includes the local stored receipt-minus-close difference. It does not reconstruct the missing post-commit timestamp. Producer data, witness bytes and the fixed-close witness validator remain unchanged.

## Derive a candidate policy for the next retained UTC day

Supply the prior independently approved policy and its pin, the publisher's retained ZIP for the next UTC day, and the accompanying `.zip.CHECKSUM` in the same archive directory. Use a new candidate output directory outside the prior policy directory and protected roots. After the new UTC day has closed and its complete archive is available, generate candidate bytes.

```text
python -B -m tools.realtime_market_feed.continuous_daily PRIOR_POLICY PRIOR_SHA256 --generate-next RETAINED_ZIP --output CANDIDATE_JSON --expires-ms UTC_EXPIRY_MS
```

The generator verifies the publisher checksum and complete 1,440-minute archive locally. It preserves the prior dataset, Holdout bound, rights and custody references and output roots. It writes the candidate and its SHA-256 with status `DAILY_POLICY_CANDIDATE_REQUIRES_OWNER_PIN`. The owner reviews the next day's rights, custody and expiry and independently records the exact candidate hash before anyone can use it as an operational pin. The generator performs no import, download or matching.

`FORWARD_DAILY_RETAINED_VERIFIED` records publisher archive integrity. `MATCH_IDEMPOTENT` comes from the separate reconciliation of that archive against a pinned WebSocket dispatch. A complete archive cannot supply a missing commit witness or upgrade a forward eligibility grade.
