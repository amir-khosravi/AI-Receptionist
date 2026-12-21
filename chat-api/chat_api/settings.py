"""Configuration from environment variables (prefix ``CHAT_``), validated at startup."""

from __future__ import annotations

from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings for one running instance. Nothing here is a secret."""

    model_config = SettingsConfigDict(env_prefix="CHAT_", extra="ignore")

    environment: Literal["local", "demo", "dev", "prod"] = "local"
    # "fake" is a scripted agent for local and frontend work without Azure; refused outside local.
    agent: Literal["foundry", "fake"] = "foundry"
    foundry_project_endpoint: str = ""
    agent_name: str = "Plumbing-Service-Coordinator"
    agent_timeout_seconds: float = Field(default=60.0, gt=0)
    # Empty means in-process stores, which only work with one replica; refused outside local.
    redis_url: str = ""
    # "entra": sign in to Redis with the managed identity (Azure Managed Redis, no access key).
    redis_auth: Literal["none", "entra"] = "none"
    # Object id of that identity: Azure Managed Redis uses it as the user name.
    redis_entra_object_id: str = ""
    # Proxies in front of the app that append to X-Forwarded-For (Container Apps ingress: 1).
    # The client address is the entry that many places from the right; 0 uses the socket peer.
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)
    # Comma-separated origins allowed to call the API from a browser (the client's website).
    allowed_origins: str = ""
    business_timezone: str = "America/Toronto"
    max_message_chars: int = Field(default=1000, ge=1)
    max_reply_chars: int = Field(default=4000, ge=1)
    max_body_bytes: int = Field(default=16_384, ge=1024)
    rate_limit_messages: int = Field(default=20, ge=1)
    rate_limit_window_seconds: int = Field(default=300, ge=1)
    # Agent turns allowed per UTC day across all clients; 0 turns the cap off. Bounds the model
    # spend of a public demo: once reached, turns are refused until midnight UTC.
    daily_turn_limit: int = Field(default=0, ge=0)
    session_ttl_seconds: int = Field(default=86_400, ge=60)
    # Upper bound on one agent turn; a second message in the same session waits for nothing and gets 409.
    session_lock_seconds: int = Field(default=90, ge=1)
    # Folder of static files served at / when set: web/test_client, or the built site (web/site/dist).
    test_client_dir: str = ""
    # Seconds between words of the fake agent's streamed reply.
    fake_agent_delay_seconds: float = Field(default=0.03, ge=0)

    @field_validator("business_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _safe_for_environment(self) -> Settings:
        if self.session_lock_seconds <= self.agent_timeout_seconds:
            raise ValueError("CHAT_SESSION_LOCK_SECONDS must be longer than CHAT_AGENT_TIMEOUT_SECONDS")
        if self.redis_auth == "entra" and not self.redis_entra_object_id:
            raise ValueError("CHAT_REDIS_ENTRA_OBJECT_ID is required when CHAT_REDIS_AUTH=entra")
        if self.agent == "foundry" and not self.foundry_project_endpoint:
            raise ValueError("CHAT_FOUNDRY_PROJECT_ENDPOINT is required when CHAT_AGENT=foundry")
        if self.environment != "local":
            if self.agent != "foundry":
                raise ValueError("the fake agent is only allowed when CHAT_ENVIRONMENT=local")
            if not self.redis_url:
                raise ValueError(
                    "CHAT_REDIS_URL is required outside local: in-process state breaks with several replicas"
                )
            if self.test_client_dir:
                raise ValueError("the test client is only served when CHAT_ENVIRONMENT=local")
        return self

    @property
    def origins(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.business_timezone)

    @property
    def place_label(self) -> str:
        """The city part of the time zone, as the agent prompt expects it ("Current Toronto date: ...")."""
        return self.business_timezone.rsplit("/", 1)[-1].replace("_", " ")
