# Atlas strategy qualification and evidence grades

This specification describes the evidence required to review a strategy. The
existing [qualification readiness packet](../../tools/pit_oos_readiness/QUALIFICATION.md),
[proof verifier](../../tools/pit_oos_readiness/proof.py), and
[Paper registration contract](../../tools/atlas_paper_registration.py) govern
admission and registration. Acceptance remains specific to the evidence,
strategy version, and approved scope.

## Acceptance criteria

1. **Freeze the experiment.** Record exact strategy and baseline versions,
   eligible universe, source and cutoff, development and evaluation periods,
   exclusion and embargo rules, costs and fill assumptions, primary paired
   metric, minimum meaningful effect, sample and coverage requirements, risk
   limits, and the trial budget. Retain every attempted comparison, including
   failures and refusals. Record owner approval before prospective collection.
2. **Prove data admissibility.** Retain the original input pins, publisher and
   receipt clocks, independent timing and custody evidence, and ordered
   consumer acknowledgements. Show that every feature was available by its
   decision cutoff. Mark gaps, conflicts, revisions and stale records
   explicitly. A matching Daily archive provides corroboration of values.
3. **Reproduce the result.** Bind the Factory result to the frozen plan, exact
   candidate, input population and code. Reproduce census and result digests
   from the same inputs. Report paired results and uncertainty, complete and
   missing observations, failed trials, modeled nonfills, costs and downside
   under the declared stress cases.
4. **Record the decision.** The frozen efficacy, coverage, risk, and cost
   criteria must all be met. Failed criteria yield a failed result. Inadequate
   evidence, sample, or uncertainty yields an inconclusive result. Preserve
   those outcomes in the ledger. Independent Audit reviews the exact cohort,
   plan, timing, custody and result. Paper registration additionally requires
   separately pinned owner trust approval and explicit per-version Paper
   authorization. A qualification decision carries zero real orders and
   trading authority `NONE`.

## Out-of-sample rules

- Use chronological development, validation and prospective evaluation windows
  fixed before evaluation. Preserve the approved embargoes. Where the signed
  proof contract applies, it checks two embargoes of at least three UTC days.
  Fit features, thresholds, variant choices and uncertainty settings on the
  permitted development evidence. Freeze decisions before the OOS window.
- Account for all reserved trials and comparisons. Use the same eligible slots,
  source versions and execution assumptions for BASE and Shadow. Retain
  missing outcomes and keep modeled nonfills in the appropriate denominator.
  No optional stopping, post-hoc window selection, or replacing a failed
  attempt with an unrecorded rerun.
- Keep the existing historical Holdout sealed and separately controlled.
  Prospective collection uses its approved, isolated scope. This document
  grants no access to sealed Holdout bytes. Any evaluation using protected
  evidence remains subject to its existing release rules.
- A change informed by evaluation results defines a new strategy version.
  Evaluate it under a new frozen plan and fresh eligible cohort with a
  documented separation from the evidence that informed the change.

## Evidence-grade ladder

| Evidence grade or state | What it supports |
| --- | --- |
| `SYNTHETIC_TESTED` | Engineering verification with generated inputs, including replay, refusals and isolated synthetic Paper. |
| `RETROSPECTIVE_NON_PIT` | Historical development and descriptive backtests, with limitations on what was known at decision time. |
| `FORWARD_UNQUALIFIED` | Observed forward data with local lineage and timing checks within its authorized scope. |
| `REAL_PROSPECTIVE_PIT_OOS` | An actual prospective Factory result in the approved frozen scope, contingent on independent timing, custody and Audit acceptance. The grade alone confers no registration authority. |

The grades describe different evidence properties. A synthetic replay, later
archive match, or locally witnessed close cannot upgrade a cohort by itself.
`REAL_PIT_OOS_BLOCKED` remains in effect until genuine independent evidence
is available and accepted. Paper approval is a separate decision. Live
trading falls outside this specification.

## Retrospective BTC paired packet

`tools/btc_frozen_plan.py` freezes a BASE/SHADOW comparison and retains its
reservation and outcome. The evaluator reads the evaluation window only.
Development and validation windows are reserved in the plan. Evaluation
starts flat and warms both arms on the same evaluation bars. The Shadow
variant changes only the slow EMA period, following the single-parameter
proposal pattern in `tools/atlas_shadow_cycle.py`.

```powershell
python tools\btc_frozen_plan.py freeze --out E:\ATLAS\reports\btc-frozen-plan.json
python tools\btc_frozen_plan.py evaluate --plan E:\ATLAS\reports\btc-frozen-plan.json --plan-sha256 <frozen-sha256> --root E:\ATLAS\DataWarehouse --out E:\ATLAS\reports\btc-pair-ledger
```

Use an existing E: reports parent. The frozen plan binds the absolute ledger
path before evaluation. Preflight refusals are retained separately in the
fixed E: BTC paired preflight directory. An interrupted reservation remains in that ledger and
spends its single attempt. The budget is local to that ledger. The output
retains synchronized daily net-return slots and the paired moving-block
statistics computed with the existing readiness helper. A PASS is a
retrospective statistical result at the frozen costs and risk limit. It carries
no independent timing, custody, prospective evidence, or promotion authority.
The signed readiness and Paper registration contracts continue to govern those
decisions.

### Synthetic qualification packaging rehearsal

```powershell
python -B -m tools.btc_qualification_rehearsal
```

The command uses its own generated candles. It builds a frozen-plan paired
result, forwards matched BASE/SHADOW returns to the existing statistics
helper, and exercises the readiness Lab's paired census with UNKNOWN horizon
observations. Modeled returns are never relabeled as observed Factory outcomes.
The output is SYNTHETIC_TESTED and retains REAL_PIT_OOS_BLOCKED.

Real Paper registration still requires independently pinned owner trust
approval, independent Audit approval for the exact strategy and prospective
cohort, actual PIT/OOS collection with independently verifiable timing and
custody, the resulting Factory lineage, and separate owner authorization to
register that exact qualified result.
