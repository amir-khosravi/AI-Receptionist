# Architecture decision records

One short page per decision: the context, what was decided, the alternatives,
and what follows from it. Records are never rewritten; a later decision
supersedes an earlier one and links back to it.

| # | Decision | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-repository-layout.md) | Repository layout by deployable unit | Accepted |
| [0003](0003-uv-ruff-mypy-pre-commit.md) | uv, ruff, mypy and pre-commit as the Python toolchain | Accepted |
| [0004](0004-python-3-13.md) | One Python version: 3.13 | Accepted |
| [0005](0005-github-actions-ci.md) | GitHub Actions CI that mirrors the commit hook | Accepted |
| [0006](0006-oidc-deploy-dev-then-prod.md) | Deploy with OIDC through dev, then an approved prod | Accepted |
| [0007](0007-key-vault-references.md) | Provider secrets in Key Vault, read through Key Vault references | Accepted |
| [0008](0008-foundry-and-agent-through-azd.md) | Foundry in Bicep, agent published by an azd hook | Accepted |
| [0009](0009-confirm-bookings-with-a-lease-and-idempotent-calendar-writes.md) | Confirm bookings with a lease and idempotent calendar writes | Accepted |
| [0010](0010-deterministic-technician-reply-parsing.md) | Parse technician replies deterministically and ask back when unclear | Accepted |
| [0011](0011-booking-lifecycle-holds-notices-and-emergencies.md) | Booking lifecycle: holds, customer notices, cancel and reschedule, emergencies | Accepted |
| [0012](0012-chat-api-fastapi-container-redis.md) | Serve the web chat from a FastAPI container with state in Redis | Accepted |
| [0013](0013-host-the-chat-api-on-container-apps.md) | Host the chat API on Container Apps, with managed Redis in prod and a sidecar in dev | Accepted (registry superseded by 0014) |
| [0014](0014-low-cost-public-demo-environment.md) | Deploy one low-cost public demo environment by default; keep dev and prod as the path to scale | Accepted |
| [0016](0016-whatsapp-provider-and-live-local-backend.md) | Message technicians over WhatsApp, and run the backend locally against the real services | Accepted |

New record: copy [0000-template.md](0000-template.md) to the next number.
