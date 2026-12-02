# Independent boundary review

- #365 target: `a41d9ac9f6dd92972b327897097197d534b62c8e`. Existing `tests/test_signed_holdout.py` uses ephemeral signatures and tests missing authority, dirty releases and incorrect cutoffs. Real owner trust provisioning is outside test scope.
- #366 target: `49b733a98b0eb05fd441f8f62531172da7a183d4`. The new fixture loads its verifier only when present. It grants no authority. The test characterizes structural receipt checks. A structurally valid nonce does not establish network response binding or replay resistance on its own. Those require transport and continuous authorization tests.
- Current main has neither proposed authority mechanism. The Clock v2 tests skip explicitly there. Run separately on the intended exact heads. Verify fixture isolation on Ubuntu and Windows before acceptance.

Independent Audit reviews the exact #365 head first. Aziz separately approves that head before any merge. Update #366 against the actual resulting main and obtain exact-head CI. Test Holdout, Trust Root and Clock together. Independent Audit reviews the actual release SHA. Aziz approves the exact #366 head before a merge is considered. A previous review or a local combined tree cannot certify a changed release.

## Exact-head characterization evidence

The pinned Clock v2 workflow runs one isolated checkout per OS. It verifies
the exact #366 commit, overlays only the PR's characterization test, and
logs the resulting Git tree. Pytest runs with repository conftest files and
third-party plugin autoload disabled. The test's only fixture imports the
implementation from that checkout. The workflow reports passed, skipped and
failed separately and requires all five cases to pass. Structural validation
does not establish replay resistance or network response binding.
