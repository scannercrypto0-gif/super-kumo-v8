# Forward Paper custody admission

This combined draft targets main and incorporates #414's revised synthetic
lifecycle and #417's evidence-bound EDGE reader. It uses the existing position
journal. It uses #347's `publish_close_snapshot` transport
artifact, the service's producer lineage and commit-return witnesses, and
`project_feed_window` with commit-witness verification and no REST producer.
Fixtures generate closed observations without a network connection.
They use dates before the existing cutoff to exercise the retrospective
fixture guard safely. Every result carries SYNTHETIC_TEST, zero orders,
and NONE trading authority.

The synthetic owner-path entry fixes the root to
`E:\ATLAS\ForwardPaper\Synthetic`. A dataset has a derived custody file
per close and a journal keyed by the exact grant digest. The test entry uses
a separate temporary directory. Both require a pinned grant and close
envelope, a no-backdating start, a bounded clock witness, a pinned detached
snapshot inside the dataset, and producer and commit evidence before
decisions. The strategy consumes only forward-window observations after
the declared start. Historical imports and seed data have no interface.
The fixture has no exchange, historical warehouse or production activation
entry point.

A prospective qualification observation grant returns custody and clock
evidence and cannot receive a registration or touch the position journal.
The synthetic activation grant must additionally pin the exact registration
and strategy version. The existing registration verifier checks independent
qualification, signed owner trust and exact scope. A valid synthetic fixture
does not confer prospective qualification or live authority.

The external grant and close pins are trust inputs. Producer receipts are
local attestations. Protect the producer, namespace and pinned-custody
issuer independently on the owner host. An attacker who can replace the
trusted grant, issuer and custody bytes is outside this fixture's trust
boundary. Journaled fixture fills are simulated from observed synthetic
closes. They establish lifecycle wiring.

## Preconditions for a real post-cutoff observation

1. Owner-blocked. Record the separate-lane Holdout interpretation, permitted
   purpose and prospective start before recording any eligible observations.
2. Owner-blocked. Record the provider and exact public spot feed, terms for
   capture, retention and use, approved symbols and intervals, dataset ID,
   E: namespace, host release, and purpose-specific grant and expiry.
3. Configure trusted pinned #347 producer custody, maintain a dedicated
   write scope, and externally verify source, event, receipt and commit
   clocks and any skew or uncertainty limits. Verify loss and restart on
   the owner host. The existing historical Holdout remains sealed.
4. Run an independently authorized qualification observation cohort with
   no Paper activation. Obtain genuinely prospective evidence and
   independent qualification.
5. Owner-blocked. Authorize the exact independently qualified and signed
   strategy version and scope for activation. Review the production adapter
   and its approved holding, outage and execution policies before enabling it.
6. Verify the first natural entry and monitored outcome through journal
   readback, retaining the observed evidence class and zero-order contract.

The retrospective reader, Holdout constant and qualification verifier are
unchanged. This draft contains no path admitting real post-cutoff observations.

## Audit follow-up

Aziz confirmed the separation design at 20:12 on December 4, 2026
(owner voice-note relay, message suffix
`QTVDMDlBRDRFQzhGRjg2NTAxREM5RkRGQzRDRkM5QzIA`). This decision covers
design only. Real forward sessions, activation, merge and execution
still require their own authorization. A
prospective start, real custody admission and activation still require
separate authorization. This branch includes the #414 evidence fixes
and #417 EDGE binding for combined synthetic review. The test runs both
reports over the same real journal bytes. The report recomputes each regime from retained admitted prices and the
pinned classifier. Missing or unverified context stays UNKNOWN. The
pinned evaluation envelope also binds report months and minimum sample.
The synthetic Scanner receipt is pinned to the admitted observation, exact
strategy and decision time. Production Scanner receipt issuance remains
outside this draft. Independently pinned synthetic outage envelopes carry
no price. The partition census checks the detached SQLite schema, all
bar/lineage/witness keys, run references and empty side tables before hashing.
Physical provenance still depends on trusted #347 snapshot issuance and
independent pins.

The synthetic activation grant carries the verified #412 Profile and DNA.
Admission checks the Profile against the registered Definition and the
DNA, and requires its holding duration and exit recovery policy to match
the grant. Evaluation is the exact Factory result already pinned by the
verified registration and checked against the registered strategy.

EDGE publishes the per-entry regime evidence verification census and an
effective input commitment over that census and the run pin. Unavailable
evidence remains UNKNOWN without hiding the change in reporting inputs.

[Issue #420](https://github.com/scannercrypto0-gif/super-kumo-v8/issues/420)
records the design confirmation. The draft remains synthetic-only.
