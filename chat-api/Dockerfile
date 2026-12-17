# syntax=docker/dockerfile:1
# Chat API image. Build from the repository root (uv.lock lives there):
#   docker build -f chat-api/Dockerfile -t chat-api .
# Base images are pinned by digest; Dependabot (docker ecosystem) proposes updates.

ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM astral/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# Build stage: resolve and install from the lock file into /app/.venv. Nothing else is copied out.
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, in their own layer: a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
COPY chat-api/pyproject.toml chat-api/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --package chat-api --no-install-workspace
COPY chat-api/chat_api chat-api/chat_api
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --package chat-api --no-editable

# Runtime stage: the interpreter, the virtual environment and an unprivileged user. No uv, no build tools.
FROM ${PYTHON_IMAGE} AS runtime
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UVICORN_HOST=0.0.0.0 \
    UVICORN_PORT=8000 \
    # Only trust X-Forwarded-For from this address; Container Apps sets it to its ingress (see chat-api/README.md).
    FORWARDED_ALLOW_IPS=127.0.0.1
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['UVICORN_PORT'] + '/healthz', timeout=2)"]
# One process per container: scale out with replicas, not workers.
CMD ["uvicorn", "chat_api.main:create", "--factory", "--proxy-headers", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "30"]
