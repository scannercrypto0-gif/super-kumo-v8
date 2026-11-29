"""Generated-only context readback for a sealed Factory research package."""
from collections import Counter
from decimal import Decimal
import json

from research_wp_r0.aql_factory_e_research_results_store_v1 import digest
from research_wp_r0.attempt_ledger import AttemptLedger
from tools.atlas_017_owner_one_shot import safe, write_immutable
from aql.warehouse.storage import canonical

STEP = 900_000
POLICY = dict(feature="BTC_CLOSE_TREND", version=1, max_age_ms=2 * STEP,
              hypothesis="Modeled net returns differ between UP and DOWN decision contexts.",
              null="No difference in modeled net returns between UP and DOWN contexts.",
              benchmark="DOWN", minimum_per_group=10, inference="DESCRIPTIVE_ONLY")


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def seal(body):
    return {**body, "sha256": digest(body)}


def verify(document, expected, field="sha256"):
    need(document.get(field) == expected
         and expected == digest({k: v for k, v in document.items() if k != field}),
         "EVOLUTION_PARENT_PIN")


def trend(bars, at):
    # A retrospective event timestamp alone cannot make a bar visible.
    eligible = [bar for bar in bars if bar["bar_close_ms"] < at
                and bar["observation_lower_bound_ms"] <= at]
    if len(eligible) < 2:
        return {"state": "UNKNOWN", "reason": "INSUFFICIENT_AVAILABLE_BARS"}
    first, last = eligible[-2:]
    if first["bar_open_ms"] + STEP != last["bar_open_ms"]:
        return {"state": "UNKNOWN", "reason": "CONTEXT_GAP"}
    if at - last["bar_close_ms"] - 1 > POLICY["max_age_ms"]:
        return {"state": "UNKNOWN", "reason": "STALE"}
    delta = Decimal(str(last["close"])) - Decimal(str(first["close"]))
    return dict(state="UP" if delta > 0 else "DOWN" if delta < 0 else "FLAT",
                source_bar_pins=[first["bar_checksum"], last["bar_checksum"]],
                available_at_ms=max(first["observation_lower_bound_ms"],
                                    last["observation_lower_bound_ms"]))


def retain_generated_context(query, query_pin, package, package_pin, path, *, fixture_reference):
    """Bind contextual observations to existing decisions without altering Factory."""
    need(fixture_reference == "GENERATED_FIXTURE_ONLY", "EVOLUTION_FIXTURE_SCOPE")
    verify(query, query_pin, "query_sha256")
    verify(package, package_pin)
    ledger = package["trade_event_ledger"]
    verify(ledger, package["factory_report"]["ledger_sha256"])
    need(ledger["source_query_sha256"] == query_pin
         and ledger["source_bytes_sha256"] == query["source_bytes_sha256"]
         and package["trading_authority"] == ledger["trading_authority"] == "NONE"
         and package["holdout"] == ledger["holdout"] == "SEALED_UNOPENED",
         "EVOLUTION_WRONG_SOURCE_OR_AUTHORITY")
    bars = query["bars"]
    events = ledger["events"]
    need(0 < len(bars) == len(events) == query["required_bar_count"] <= 96
         and [x["bar_open_ms"] for x in events] == [
             query["start_ms"] + i * STEP for i in range(len(events))]
         and [x["bar_open_ms"] for x in bars] == [x["bar_open_ms"] for x in events]
         and all(b["bar_close_ms"] == b["bar_open_ms"] + STEP - 1
                 and b["bar_close_ms"] + 1 <= b["observation_lower_bound_ms"]
                 <= query["decision_cutoff_ms"] for b in bars)
         and all(e["decision_cutoff_ms"] == e["bar_open_ms"] + STEP for e in events),
         "EVOLUTION_WINDOW_OR_DENOMINATOR")
    rows = [seal(dict(decision_sha256=event["scanner_event_sha256"],
                      decision_ms=event["decision_cutoff_ms"],
                      signal=event["signal_state"], execution=event["execution_state"],
                      context=trend(bars, event["decision_cutoff_ms"]))) for event in events]
    entries = {event["bar_open_ms"] + STEP: row for event, row in zip(events, rows)
               if event["execution_state"] == "MODELED_ENTRY_AT_NEXT_OBSERVED_OPEN"}
    outcomes = []
    for item in ledger["outcomes"]:
        parent = entries.get(item["entry_open_ms"])
        need(parent is not None, "EVOLUTION_OUTCOME_JOIN")
        outcomes.append(dict(outcome_sha256=digest(item), context_sha256=parent["sha256"],
                             status=item["status"], net_return=item["modeled_net_return"]))
    by_context = {row["sha256"]: row["context"]["state"] for row in rows}
    groups = Counter((by_context[item["context_sha256"]], item["status"]) for item in outcomes)
    descriptive = [
        {"context": context, "outcome_status": status, "count": count}
        for (context, status), count in sorted(groups.items())
    ]
    memory = seal(dict(schema="aql.research.generated-context-memory.v1",
                       evidence=fixture_reference, historical_pit="NOT_ATTESTED",
                       query_sha256=query_pin, factory_package_sha256=package_pin,
                       strategy_sha256=ledger["strategy_digest"], cost_sha256=ledger["policy_sha256"],
                       config_sha256=ledger["config_sha256"], source_sha256=query["source_bytes_sha256"],
                       window=[query["start_ms"], query["end_exclusive_ms"]],
                       policy=POLICY, policy_sha256=digest(POLICY), decisions=rows, outcomes=outcomes,
                       descriptive_census=descriptive, hypothesis_status="PROPOSED_UNTESTED",
                       rights_reference=fixture_reference, holdout="SEALED_UNOPENED",
                       trading_authority="NONE"))
    write_immutable(path, canonical(memory))
    return memory

def catalog_generated_context(memories, destination, *, attempt_ledgers=()):
    """Produce a deterministic index of externally pinned, retained fixture memories."""
    need(0 < len(memories) <= 32, "EVOLUTION_CATALOG_BUDGET")
    target = safe(destination, required=False)
    entries = {}
    for path, pin in memories:
        path = safe(path)
        need(path != target and path.is_file() and path.stat().st_nlink == 1,
             "EVOLUTION_CATALOG_FILE_SCOPE")
        with path.open("rb") as stream:
            raw = stream.read(262145)
        need(0 < len(raw) <= 262144, "EVOLUTION_CATALOG_FILE_BUDGET")
        memory = json.loads(raw)
        verify(memory, pin)
        need(memory["schema"] == "aql.research.generated-context-memory.v1"
             and memory["evidence"] == "GENERATED_FIXTURE_ONLY"
             and memory["holdout"] == "SEALED_UNOPENED"
             and memory["trading_authority"] == "NONE", "EVOLUTION_CATALOG_AUTHORITY")
        identity = digest({k: memory[k] for k in (
            "source_sha256", "window", "query_sha256", "strategy_sha256",
            "config_sha256", "cost_sha256", "policy_sha256")})
        row = dict(experiment_context_sha256=identity, memory_sha256=pin,
                   factory_package_sha256=memory["factory_package_sha256"],
                   decisions=len(memory["decisions"]),
                   outcome_census=dict(Counter(item["status"] for item in memory["outcomes"])),
                   signal_census=dict(Counter(item["signal"] for item in memory["decisions"])),
                   execution_census=dict(Counter(item["execution"] for item in memory["decisions"])))
        need(entries.get(identity, row) == row, "EVOLUTION_CATALOG_CONFLICT")
        entries[identity] = row
    need(len(attempt_ledgers) <= 8, "EVOLUTION_ATTEMPT_LEDGER_BUDGET")
    checkpoints = {}
    identities = {}
    histories = {}
    for ledger, anchor in attempt_ledgers:
        need(isinstance(ledger, AttemptLedger), "EVOLUTION_ATTEMPT_LEDGER_TYPE")
        events, checkpoint = ledger.snapshot()
        need(checkpoint == anchor and 0 < len(events) <= 256, "EVOLUTION_ATTEMPT_CHECKPOINT")
        checkpoints[checkpoint[1]] = list(checkpoint)
        ledger_histories = {}
        for event in events:
            pin = digest(event)
            identity = (event["family_id"], event["candidate_id"])
            ledger_histories.setdefault(identity, []).append(pin)
            parents = dict(input_digest=event["input_digest"],
                           strategy_digest=event.get("strategy_digest"))
            row = identities.setdefault(identity, dict(parents=parents, transitions={}))
            state = event["state"]
            transitions = row["transitions"]
            need(row["parents"] == parents and transitions.get(state, pin) == pin,
                 "EVOLUTION_ATTEMPT_CONFLICT")
            transitions[state] = pin
        for identity, history in ledger_histories.items():
            prior = histories.get(identity, history)
            shared = min(len(prior), len(history))
            # A merged attempt must be one observed native-valid history, not
            # a union of incompatible terminal branches from distinct ledgers.
            need(prior[:shared] == history[:shared], "EVOLUTION_ATTEMPT_HISTORY_CONFLICT")
            histories[identity] = history if len(history) > len(prior) else prior
    attempts = [dict(family_id=family, candidate_id=candidate, **row)
                for (family, candidate), row in sorted(identities.items())]
    catalog = seal(dict(schema="aql.research.generated-context-catalog.v1",
                        evidence="GENERATED_FIXTURE_ONLY", trading_authority="NONE",
                        records=[entries[key] for key in sorted(entries)],
                        attempts=attempts,
                        attempt_checkpoints=[checkpoints[key] for key in sorted(checkpoints)]))
    write_immutable(target, canonical(catalog))
    return catalog
