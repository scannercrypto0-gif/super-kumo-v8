# AQL-DESIGN-OPPORTUNITY-CENSUS-001

**Design proposal, not an operational approval**

## Independent opportunity census

The producer commits the full opportunity population from admitted inputs before strategy filtering. Bind the run ID, exact strategy version and definition digest, symbol and interval scope, half-open window, decision cutoff, and input evidence digest. Commit an ordered set of stable opportunity IDs with their observation identities and include the count. Retain the producer's authentic receipt independently of the downstream results. The [offline adapter proposal](https://github.com/scannercrypto0-gif/super-kumo-v8/pull/438) supplies the run, input, strategy and decision-cutoff bindings that the census verifier would cross-check.

The consumer verifies the producer and scope, then reconciles all census IDs against delivery and decision evidence. Accepted, rejected and deferred opportunities each need a disposition. A missing delivery or decision remains explicitly unresolved. Extra or duplicate identities and mismatched pins fail verification. An independently verified empty census is meaningful; absent evidence leaves coverage unverified. Executed trades alone cannot establish opportunity completeness. The existing [position evidence coverage checker](../../src/aql/observation/position_evidence_coverage.py) compares against a caller-supplied census and retains that boundary until the producer and verifier exist.

## Forward Decision Receipt boundary

For a separately authorized forward run, an independent receipt would bind admitted forward-observation identities and availability evidence to the qualified registration, exact strategy version, and decision time. Historical receipts cannot prove forward admission. The detailed receipt, verifier and operational contract are deferred. Holdout stays at `1795392000000`, with `orders=0` and `trading_authority=NONE`.

## Nine acquisition and MCP visibility

The [sealed Nine summary](../../tools/warehouse_nine.py#L463) lacks a publication timestamp and producer identity. Its aggregate status does not bind the facts [checked by require_eth()](../../tools/warehouse_nine.py#L195), including current ledger and ETH marker lineage, authority, retained receipt set and full-acquisition exhaustion. A digest verifies the reported bytes; freshness and native completion need additional evidence.

MCP Nine visibility first needs a producer-bound receipt covering publication time, producer identity, coin scope, report and obstacle digests, and the required native completion evidence. Keep Nine evidence separate from legacy History health. Where the producer receipt is missing or invalid, Nine completion remains unverified.
