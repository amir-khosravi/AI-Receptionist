# 0005. GitHub Actions CI that mirrors the commit hook

- Status: Accepted
- Date: 2026-12-16

## Context

There was no CI. The pre-commit hook (ADR 0003) only runs on machines where someone
installed it, the unit tests used an in-memory fake of Table Storage that nothing
compared with the real service, and the Bicep templates were only compiled when
someone deployed.

## Decision

Three workflows in `.github/workflows/`:

- **ci.yml** on every pull request and push to `main`:
  - *lint*: `uv sync --locked`, ruff (with inline annotations), ruff format, mypy, then the
    rest of `.pre-commit-config.yaml` (lock file and `requirements.txt` in step, YAML/JSON,
    private keys). CI and the local hook run the same checks from the same config.
  - *test*: pytest with coverage, with **Azurite** (the storage emulator) as a service
    container. `backend/tests/test_store_contract.py` runs one set of assertions against
    both `MemoryStore` and the real `TableStore`, so the fake cannot drift from Azure
    unnoticed. Coverage of `backend/receptionist` has a floor (`fail_under`) that is a
    ratchet: it only goes up.
  - *bicep*: build and lint `infra/main.bicep`; any warning fails the job.
- **security.yml**: CodeQL for Python and for the workflows themselves, dependency review
  on pull requests, `pip-audit` of the exact deployed requirements, and gitleaks over the
  whole git history. It also runs weekly, because a new CVE appears without a code change.
- **Dependabot** opens weekly grouped updates for GitHub Actions and uv dependencies.

Every third-party action is pinned to a full commit SHA with the version in a comment;
Dependabot updates the pins. Workflows default to `contents: read` and grant more per job.

## Alternatives considered

- Azure Pipelines — integrates with Azure, but the code, reviews and security alerts are
  already on GitHub; one system is less to explain and to secure.
- Running only `pre-commit run --all-files` in CI — one step, but ruff annotations on the
  diff and separate pass/fail lines for lint, types and tests are easier to read in a review.
- Pinning actions by tag (`@v7`) — shorter, but a tag can be moved to malicious code
  (the tj-actions incident in 2025); a SHA cannot.
- gitleaks-action — needs a licence key for organisation repositories and repository
  access; the release binary, verified by checksum, does the same with nothing extra.
- Testing TableStore against a real storage account — the truest check, but needs cloud
  credentials in CI and costs money; Azurite covers the API surface we use.

## Consequences

- A pull request shows whether it lints, type-checks, passes tests against real Table
  Storage semantics and compiles its infrastructure, before anyone reviews it.
- The coverage floor and the mypy list must be raised as tests and types are added.
- `deploy.yml` reuses `ci.yml`, so a deployment can never skip a check.

## Interview question this answers

"What does your CI do, and why those steps?" — It runs the same checks a developer runs
locally, from the same config, so "works on my machine" and "passes CI" mean the same thing.
Tests run against a storage emulator as well as the in-memory fake, so the fake stays
honest. Security scanning covers code, dependencies and secrets, and actions are pinned by
SHA because the pipeline itself is part of the supply chain.
