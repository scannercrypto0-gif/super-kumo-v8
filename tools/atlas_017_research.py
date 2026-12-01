"""Run one bounded retrospective Generic H experiment on a detached warehouse export."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat

from research_wp_r0 import aql_factory_h_generic_signal_adapter_v1 as factory
from research_wp_r0.aql_factory_e_research_results_store_v1 import digest, migrate_store_v2
from research_wp_r0.aql_factory_h_research_package_v1 import TABLE
from research_wp_r0.aql_warehouse_research_export_v1 import need, query_export
from tools.atlas_holdout import HOLDOUT_START_MS
from tools.atlas_h_generic_secretary_bridge import deliver_generic_research_wait
from tools.scanner_strategy_f import research_strategy_plugin as scanner


def seal(body):
    return {**body, "sha256": digest(body)}


def run(export, export_sha, definition, costs, output, *, rights_reference, valid_until_ms):
    query = query_export(export, expected_sha256=export_sha)
    need(query["end_exclusive_ms"] <= HOLDOUT_START_MS, "017_DETACHED_EXPORT_HOLDOUT_SCOPE")
    need(query["required_bar_count"] <= 96, "SLICE_BAR_BUDGET")
    output = Path(output).absolute()
    source_parent = Path(export).absolute().parent
    need(not output.is_relative_to(source_parent) and not source_parent.is_relative_to(output),
         "SLICE_OUTPUT_SOURCE_OVERLAP")
    for path in (output, *output.parents):
        if path.exists() or path.is_symlink():
            info = path.lstat()
            need(not stat.S_ISLNK(info.st_mode)
                 and not getattr(info, "st_file_attributes", 0) & 0x400, "SLICE_OUTPUT_LINK")
    from time import time_ns
    need(type(rights_reference) is str and bool(rights_reference.strip())
         and type(valid_until_ms) is int and valid_until_ms > time_ns() // 1_000_000,
         "SLICE_AUTHORITY_REQUIRED")
    plugin = scanner.register_strategy_plugin(
        definition, config_digest=scanner.manual_config_digest(definition))
    policy = scanner.research_signal_policy(source_class="OWNER_LOCAL_RECOVERY_DIAGNOSTIC")
    custody = (export, export_sha)
    batch = scanner.evaluate_strategy_plugin(plugin, query, warehouse_root=None, policy=policy,
                                             warehouse_export=custody)
    scope = {k: query[k] for k in ("dataset_id", "version", "source_bytes_sha256",
                                   "manifest_integrity_sha256", "query_sha256", "decision_cutoff_ms")}
    scope.update(rights_reference=rights_reference, valid_until_ms=valid_until_ms)
    code_pin = sha256(Path(factory.__file__).read_bytes()).hexdigest()
    experiment = "RESEARCH-H-GENERIC-017-" + digest([query["query_sha256"], plugin["sha256"],
                                             policy["sha256"], costs, code_pin, scope])[:32]
    packet = seal(dict(
        schema=factory.SCHEMA, experiment_id=experiment, strategy_plugin=plugin,
        scanner_signal_policy=policy, scanner_signal_batch=batch, core_query=query,
        operator_cost_policy=costs, factory_code_sha256=code_pin,
        source_query_sha256=query["query_sha256"], source_bytes_sha256=export_sha,
        manifest_integrity_sha256=query["manifest_integrity_sha256"],
        strategy_definition_sha256=plugin["payload"]["definition_digest"],
        strategy_plugin_sha256=plugin["sha256"], config_sha256=plugin["payload"]["config_digest"],
        scanner_policy_sha256=policy["sha256"], scanner_evaluator_code_sha256=scanner._code_sha(),
        decision_cutoff_ms=query["decision_cutoff_ms"], holdout="SEALED_UNOPENED",
        historical_pit="NOT_ATTESTED", trading_authority="NONE", source_ack_sha256=None,
        strategy_approval_sha256=None, factory_consumer_ack_sha256=None))
    output.mkdir(parents=True, exist_ok=True)
    job = output / experiment
    job.mkdir(exist_ok=True)
    need(not job.is_symlink() and not getattr(job.lstat(), "st_file_attributes", 0) & 0x400,
         "SLICE_JOB_LINK")
    db = job / "results.sqlite"
    need(not db.is_symlink() and (not db.exists() or
         (db.is_file() and db.stat().st_nlink == 1
          and not getattr(db.lstat(), "st_file_attributes", 0) & 0x400)), "SLICE_RESULTS_SCOPE")
    migrate_store_v2(db)
    result = factory.run_factory_h_generic_research(packet, db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        package = json.loads(connection.execute(
            f"SELECT document FROM {TABLE} WHERE experiment_id=?", (experiment,)).fetchone()[0])
    route = dict(secretary_root=job / "secretary", packet=packet, factory_package=package,
                 factory_result=result, warehouse_export=custody)
    evidence = deliver_generic_research_wait(**route, lane="EXPERIMENTAL", source_scope=scope)
    wait = deliver_generic_research_wait(**route)
    return dict(export_sha256=export_sha, registry_sha256=query["manifest_integrity_sha256"],
                query_sha256=query["query_sha256"], opportunities=batch["payload"]["signal_counts"],
                modeled=package["scientific_lab"]["metrics"], experimental=evidence, secretary=wait)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    args = parser.parse_args()
    with args.plan.open("rb") as handle:
        raw = handle.read(131073)
    need(len(raw) <= 131072 and sha256(raw).hexdigest() == args.plan_sha256, "SLICE_PLAN_PIN")
    plan = json.loads(raw)
    need(set(plan) == {"export", "export_sha", "definition", "costs", "output",
                       "rights_reference", "valid_until_ms"}, "SLICE_PLAN_SHAPE")
    print(json.dumps(run(**plan), sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
