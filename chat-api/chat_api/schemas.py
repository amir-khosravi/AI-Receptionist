"""Request and response bodies of the public API (see web/INTEGRATION.md)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["ok", "filtered", "invalid", "rate_limited", "daily_limit", "busy", "unavailable"]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: str | None = Field(
        default=None, max_length=128, description="Server-issued id; omit on the first turn."
    )
    message: str = Field(
        max_length=8000, description="The customer's text; the configured limit is checked after cleaning."
    )
    website: str = Field(default="", max_length=200, description="Honeypot. Real browsers leave it empty.")


class ChatResponse(BaseModel):
    status: Status
    reply: str
    session_id: str | None = None
    retry_after_seconds: int | None = None


class Info(BaseModel):
    agent: Literal["live", "scripted"]


class Health(BaseModel):
    status: Literal["ok", "unavailable"]
