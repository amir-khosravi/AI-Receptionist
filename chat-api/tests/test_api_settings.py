"""Startup validation: unsafe combinations fail before the app serves anything."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chat_api.settings import Settings

ENDPOINT = "https://example.services.ai.azure.com/api/projects/receptionist"


def test_defaults_need_a_foundry_endpoint() -> None:
    with pytest.raises(ValidationError, match="FOUNDRY_PROJECT_ENDPOINT"):
        Settings()


def test_cloud_environments_require_redis_and_the_real_agent() -> None:
    with pytest.raises(ValidationError, match="REDIS_URL"):
        Settings(environment="prod", foundry_project_endpoint=ENDPOINT)
    with pytest.raises(ValidationError, match="fake agent"):
        Settings(environment="dev", agent="fake", redis_url="redis://cache:6379")
    with pytest.raises(ValidationError, match="test client"):
        Settings(environment="dev", foundry_project_endpoint=ENDPOINT, redis_url="redis://r", test_client_dir="web")

    Settings(environment="prod", foundry_project_endpoint=ENDPOINT, redis_url="rediss://cache:6380")
    with pytest.raises(ValidationError, match="fake agent"):
        Settings(environment="demo", agent="fake", redis_url="redis://localhost:6379")


def test_the_turn_lock_outlives_the_agent_timeout() -> None:
    with pytest.raises(ValidationError, match="LOCK_SECONDS"):
        Settings(agent="fake", agent_timeout_seconds=120, session_lock_seconds=90)


def test_entra_redis_needs_the_identity_object_id() -> None:
    with pytest.raises(ValidationError, match="REDIS_ENTRA_OBJECT_ID"):
        Settings(agent="fake", redis_url="rediss://cache:10000", redis_auth="entra")


def test_unknown_time_zone_is_rejected() -> None:
    with pytest.raises(ValidationError, match="time zone"):
        Settings(agent="fake", business_timezone="Mars/Olympus")


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAT_AGENT", "fake")
    monkeypatch.setenv("CHAT_ALLOWED_ORIGINS", "https://a.example/, https://b.example ,")
    monkeypatch.setenv("CHAT_BUSINESS_TIMEZONE", "America/New_York")

    settings = Settings()

    assert settings.origins == ["https://a.example", "https://b.example"]
    assert settings.place_label == "New York"


def test_openapi_docs_are_hidden_in_prod() -> None:
    from fastapi.testclient import TestClient

    from chat_api.app import create_app

    prod = Settings(environment="prod", foundry_project_endpoint=ENDPOINT, redis_url="redis://r")
    local = Settings(agent="fake")
    # services are built in the lifespan, which these requests do not start
    assert TestClient(create_app(prod)).get("/openapi.json").status_code == 404
    assert TestClient(create_app(local)).get("/openapi.json").status_code == 200
