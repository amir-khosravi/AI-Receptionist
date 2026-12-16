# 0003. uv, ruff, mypy and pre-commit as the Python toolchain

- Status: Accepted
- Date: 2026-12-16

## Context

Dependencies were listed unpinned in `requirements.txt`, including the beta
floor `azure-functions>=2.2.0b3`, so two deploys a week apart could run
different code. There was no lock file, no type checker, and ruff reported 204
findings with nothing enforcing it.

## Decision

- **uv** manages the environment. `pyproject.toml` is the single list of
  dependencies (runtime, plus `dev`, `ops` and `docs` groups); `uv.lock` pins
  every transitive version. `backend/requirements.txt` is exported from the lock,
  with hashes, because the Azure Functions remote build installs from it.
- **ruff** is both linter and formatter (line length 120). `E501` is left to the
  formatter; what remains are long strings such as MCP tool descriptions.
- **mypy** checks `backend/`. Modules that had errors when it was introduced are
  in a ratchet list in `pyproject.toml`; the list only shrinks.
- **pre-commit** runs whitespace and file checks, ruff, `uv lock --check`, the
  requirements export and mypy on every commit.
- `.gitattributes` stores and checks out text as LF, so Windows clones stop
  showing whole-file diffs.

## Alternatives considered

- pip-tools — locks well but is slower and does not manage Python versions.
- Poetry — mature, but slower, and its lock file cannot be exported as cleanly
  for the Functions build.
- black + isort + flake8 — three tools doing what ruff does in one, much slower.
- pyright — equally good; mypy is the more common choice in Python job
  descriptions and has the simpler config for a ratchet.
- Fix every mypy error now — most of them are `Optional` values used without a
  check; fixing them changes behaviour, which belongs in the backend refactor
  with tests, not in a tooling change.

## Consequences

- Builds are reproducible: CI, a laptop and Azure install the same versions.
- Hash-checked requirements mean a tampered package on the index fails the build.
- Adding a dependency is `uv add`, never a hand edit of `requirements.txt`.
- Formatting churn happened once, in a commit listed in `.git-blame-ignore-revs`.

## Interview question this answers

"How do you make Python builds reproducible?" — One `pyproject.toml`, a lock
file with every transitive version and hash, an exported requirements file for
platforms that need one, and a pre-commit hook that keeps them in step.
