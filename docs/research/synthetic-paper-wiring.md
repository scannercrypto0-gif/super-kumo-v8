# Synthetic BTC Paper wiring

The test builds a local warehouse with generated BTC candles and an
independently signed synthetic fixture for the existing qualified Paper
registration. It reads the same approved window through the BTC research
runner and the registered Paper runner. They share the warehouse and scope,
not the strategy signal. Paper uses the exact registered strategy, while the
BTC research runner uses its existing EMA strategy.

Paper evaluates closed 15-minute projections, records modeled next-open
position events, and produces its existing sealed report. The new
`atlas_paper_report_bridge.reconcile` joins **the sealed Paper report** and
**the reopened durable position journal**. It checks the independently
supplied report pin, bounded pre-Holdout scope, the journal's hash chain and
the exact ordered events. The resulting reconciliation receipt records no
approval, execution instruction or trading authority.

The test also sends the same synthetic warehouse window and registered
strategy through the existing Atlas 017 Core/Scanner/Factory/Secretary
research route. It reads back `WAIT_RESEARCH_REVIEW` with no ACKs and Paper
not activated on that route. Core/Secretary does not take Paper lifecycle
events as an authorization input. The existing route and its gates are
unchanged.

Run the synthetic-only test from the repository root:

```powershell
python -B -m pytest -q tests/paper_sim/test_btc_paper_synthetic_e2e.py
```

The test needs the same OpenSSL prerequisite as qualified registration.
It uses generated files, rejects socket access and verifies that the
warehouse inventory remains unchanged. No owner data, exchange, network,
live orders or historical PIT/OOS claim is involved.
