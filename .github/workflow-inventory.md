# Workflow inventory and check status

[Complete inventory](workflow-inventory.tsv) contains all 59 baseline workflows.

The bounded quality workflow runs on pull requests whose changed paths match
its filter. This includes eligible PRs targeting main. It also declares manual
dispatch and has no push trigger. Required Check status is unverified and must
be determined from Branch Protection and applicable Rulesets. YAML describes
workflow triggers and does not establish repository enforcement.

The credential filename patterns protect ordinary local paths. Reviewed,
synthetic-only fixtures may use `tests/fixtures/synthetic-credentials/`,
including nested directories. The exception makes those files visible to Git.
Review and secret scanning remain separate from ignore rules.
