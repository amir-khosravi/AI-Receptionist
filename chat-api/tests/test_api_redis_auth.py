"""Entra sign-in to Azure Managed Redis: token caching and refresh, and wiring from settings."""

from __future__ import annotations

import asyncio
from datetime import date

from conftest import Clock

from chat_api.app import build_services
from chat_api.settings import Settings
from chat_api.state import EntraCredentialProvider, RedisState

OBJECT_ID = "11111111-2222-3333-4444-555555555555"


def test_token_is_cached_until_five_minutes_before_expiry() -> None:
    clock = Clock(start=1000.0)
    issued: list[int] = []

    async def fetch() -> tuple[str, int]:
        issued.append(1)
        return f"token-{len(issued)}", int(clock() + 3600)

    provider = EntraCredentialProvider(OBJECT_ID, fetch, clock=clock)

    async def scenario() -> list[tuple[str, str]]:
        first = await provider.get_credentials_async()
        clock.advance(3600 - 301)
        second = await provider.get_credentials_async()
        clock.advance(2)
        third = await provider.get_credentials_async()
        return [first, second, third]

    assert asyncio.run(scenario()) == [(OBJECT_ID, "token-1"), (OBJECT_ID, "token-1"), (OBJECT_ID, "token-2")]


def test_concurrent_connections_share_one_token_request() -> None:
    calls: list[int] = []

    async def fetch() -> tuple[str, int]:
        calls.append(1)
        await asyncio.sleep(0.01)
        return "token", 4_000_000_000

    provider = EntraCredentialProvider(OBJECT_ID, fetch)

    async def scenario() -> None:
        await asyncio.gather(*(provider.get_credentials_async() for _ in range(5)))

    asyncio.run(scenario())
    assert len(calls) == 1


def test_settings_with_entra_build_a_redis_state_with_the_provider() -> None:
    settings = Settings(
        environment="prod",
        foundry_project_endpoint="https://example.services.ai.azure.com/api/projects/p",
        redis_url="rediss://cache.example.redis.azure.net:10000",
        redis_auth="entra",
        redis_entra_object_id=OBJECT_ID,
    )

    services = build_services(settings)

    assert isinstance(services.state, RedisState)
    pool = services.state._redis.connection_pool
    assert isinstance(pool.connection_kwargs["credential_provider"], EntraCredentialProvider)
    assert isinstance(services.today(), date)
