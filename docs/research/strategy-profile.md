# Strategy profile proposal

The descriptive JSON schema `aql.strategy-profile.v2` carries the verified
Definition and applicable DNA V2 SHA-256 pins and has a separate digest.
Its category is LONG_TERM, SWING, SCALPING or LONG_TERM_INVESTMENT.
Primary and preferred indicator reference lists describe the profile.
The DNA retains its independent essential and supporting decision roles.
The profile declares holding time and eligible-observation exit recovery.

Freeze separate `market_regimes` and `coin_regimes` hypotheses using R1, R2,
and R3. Volatility is separate context. Missing data is UNKNOWN and
missing macro or news is UNAVAILABLE. The profile grants no authority.

The same observation identity is presented to each candidate before its
filter runs. Record deliberate rejection and technical non-receipt separately.

The GitHub comparison is against main. This branch contains no #410 or
#411 changes. Draft #415 separately implements the Definition/DNA binding,
directional regimes, holding policy, immutable Shadow copying and shared
opportunity accounting. This revision uses the same approach with separate
market/coin hypotheses and filter callbacks. Neither draft adds a
production Scanner integration or changes qualification.

## Later Factory and live Paper handoffs

Freeze one to four Shadow copies with explicit parameter diffs and parent
strategy and Factory evidence pins. Hash each child definition and its own
profile. Run each through Factory and account for every attempt under the same
frozen trial budget. Keep per-child test evidence and independent qualification.
Existing Paper admission still requires exact signed registration and owner
trust for each strategy and scope.

For a shared live track, send each admitted candidate the same ordered closed
candle IDs and decision slots. Freeze fill assumptions and market input
availability, record missing decisions, keep per-strategy position journals, and
compare both common-slot results and coverage. Resume from verified slot and
journal checkpoints. The live feed, clock evidence, Scanner routing and Secretary
exit/readback require separate review.

A versioned Paper decision context should bind the strategy and profile digests
to decision time, closed candle ID, indicator references and numeric values with
their availability, and news state with provenance or UNAVAILABLE. Collect this
at both entry and exit decisions. The existing replay records an entry
market-state snapshot. Exit market state and numeric indicator values are
pending. A context reader should preserve the distinction when reading old
journal events.

The schema is descriptive. Existing registration, Holdout `1795392000000`,
`orders=0`, and `trading_authority=NONE` remain in force.

## Strategy by regime results proposal

Use `aql.strategy-regime-results.v1` as a descriptive Paper or Lab export.
Before testing, freeze the definitions of regimes 1, 2 and 3, the causal
input availability rules, an unknown bucket, minimum sample and coverage,
cost assumptions, the return and drawdown methods, and the interval
estimator. The labels in the profile describe hypotheses and do not
supply the regime classifier.

| Record | Fields |
| --- | --- |
| Report pins | Strategy, profile, regime definitions, evaluation protocol, costs, input journal or Lab artifact, report digest |
| Group key | Strategy digest, regime ID at entry decision, UTC month, outcome source |
| Counts and coverage | Closed trades, wins, losses, break-evens, open and unknown outcomes, expected and eligible decision slots |
| Win rate | Net-positive closed trades divided by closed trades, interval bounds, confidence level, estimation method |
| Net expectancy | Mean net return per closed trade after fees and slippage, with notional basis and cost assumptions |
| Risk and return | Maximum drawdown and monthly return, with mark frequency, month attribution, and equity basis |
| Sample status | Minimum-sample and coverage flags, with unavailable reasons and explicit empty rows |

Closed-trade statistics attribute a trade to its entry-decision regime and
UTC entry month. For a marked Paper sleeve, compute the monthly return from
the equity at the two UTC month boundaries and drawdown from the marked
equity path. Keep that sleeve metric distinct from the compounded return of
closed trades assigned to the entry month. When the required marks or
interval inputs are unavailable, report the affected statistic as unavailable.
Account for dependence between outcomes in the preregistered interval method.

Freeze Shadow comparison criteria, costs, minimum effect, uncertainty method
and trial budget before testing. Confirm the selected comparisons on a fresh
window. Report sample size and uncertainty with win rate. No fixed 60–70%
win-rate gate or promotion follows from this report.
