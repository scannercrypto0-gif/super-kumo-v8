# Synthetic research readiness

| Boundary | State | Evidence or next check |
| --- | --- | --- |
| Observation cutoff and provenance | DONE, synthetic contract | New timestamp-boundary, stale/future/provenance and canonical replay checks. |
| Research integration | PARTIAL | Follow Core in `tools/atlas_core_intake.py` through Factory in `tools/atlas_018_research_tick.py` and the Scanner strategy plugin in `tools/scanner_strategy_f/research_strategy_plugin.py`. Use the existing retrospective tests to exercise the Warehouse export and `research_wp_r0`. Frozen prospective evidence is a separate boundary. |
| Paper and Observation lifecycle | PARTIAL | `src/aql/paper_sim/engine.py` reduces WATCH, ARMED, TRIGGERED and CLOSED states. `src/aql/observation/contracts.py` classifies observed, rejected, expired and no_fill dispositions. The Paper reducer replays journal commands and verifies each state. Existing Paper tests cover duplicate events and gap behavior. |
| Reconnect, restart, durable receipts | PARTIAL | Reuse the G1 and realtime offline tests. Synthetic evidence does not certify the operating slot. |
| Disk budget, queue pressure and Daily reporting | NOT_TESTED by this change | Require separate documented load and recovery measurements. |
| Real PIT/OOS, operational approval and Continuous | BLOCKED | No prospective evidence or approval follows from these tests. |

No Paper or real-data execution is activated.
