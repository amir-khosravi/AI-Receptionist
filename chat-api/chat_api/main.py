"""Process entry point: ``uvicorn chat_api.main:create --factory``."""

from __future__ import annotations

from fastapi import FastAPI

from .app import create_app
from .logs import configure_logging
from .settings import Settings


def create() -> FastAPI:
    configure_logging()
    return create_app(Settings())
