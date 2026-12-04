# Proposed directional regime definition

Compare the latest closed one-minute price with the close 60 candles earlier.
A gain of at least 50 bps is R1, a loss of at least 50 bps is R2, and the
interior band is R3. A one-hour horizon is transparent for the first
intraday experiment. The deadband avoids calling small moves directional.
These are proposed values without empirical calibration or owner approval.

Require all 61 contiguous observations by decision time. Missing, invalid
or conflicting candles yield UNKNOWN. Compute BTC context and the traded
coin independently. Volatility, liquidity, macro and news stay separate.
Freeze and retain the definition pin before formal evaluation. The proposal
offers no authority to activate a classifier or trade.

Callers must pass both proposed parameters explicitly. Formal evaluation
requires owner approval of the pinned definition, causal price inputs,
BTC and per-coin scopes, 61-observation warm-up for this proposal,
transition at each eligible close, and UNKNOWN handling. No smoothing
or hysteresis is proposed. Macro and news remain optional context.
