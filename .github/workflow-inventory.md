# Workflow inventory and check status

[Complete inventory](workflow-inventory.tsv) contains all 59 baseline workflows.

The bounded quality workflow runs on pull requests whose changed paths match
its filter. This includes eligible PRs targeting main. It also declares manual
dispatch and has no push trigger. The supplied AUDIT Round 13 follow-up
records the `ATLAS main release review` ruleset and its two required checks:
`G1 Tests (windows-latest)` and `G1 Tests (ubuntu-latest)`. The quality check
is outside that recorded list. Classic Branch Protection and bypass actors
remain unverified. YAML describes triggers and cannot establish required
check status. This update makes no policy or ruleset changes.

The credential filename patterns protect ordinary local paths. Reviewed,
synthetic-only fixtures may use `tests/fixtures/synthetic-credentials/`,
including nested directories. The exception makes those files visible to Git.
Review and secret scanning remain separate from ignore rules.

## Reproduce the baseline match

From the repository root, run `python .github/verify-workflow-inventory.py`.
The verifier reads the pinned Git tree, matches each unique YAML path to its
Git blob ID, and verifies the SHA-256 of each blob. Result: 59/59, with zero
duplicate, missing, or extra rows and zero hash mismatches.

`push_to_main` and `pr_base_main` evaluate the branch filters independently.
Eligible events still depend on the recorded path, activity and job filters.
The baseline has 2 push-to-main eligible and 56 PR-base-main eligible files.

Static review found no explicit secret references, write grants, or
`pull_request_target` declarations in these 59 YAML files. The permissions
column identifies inherited defaults as unverified. External references
appear in all 59 files. Literal command indicators of downloads, package
installs, fetches or URLs appear in 44. These indicators do not resolve
transitive actions, reusable workflows, inherited permissions or script
behavior. The raw trigger declarations and job conditions are preserved
for review.

Inventory status applies to the static snapshot. Exact-head CI is marked
`UNVERIFIED` where individual run IDs could not be resolved for this SHA.
GitHub's connector returned no runs for the exact baseline and the REST
request was denied. See the [baseline commit checks](https://github.com/scannercrypto0-gif/super-kumo-v8/commit/8418969e707891792018c3c1862653b9e5a6007c/checks)
for baseline context. Separately, the previous #369 head has real runs for
[G1](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46676482308)
and [bounded quality](https://github.com/scannercrypto0-gif/super-kumo-v8/actions/runs/46676481532).
Those runs apply to `5c65fe8e` and are not used as evidence for baseline rows.
