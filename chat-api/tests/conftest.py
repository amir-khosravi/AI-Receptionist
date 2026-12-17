"""Fixtures for the chat API tests. In memory only: no Azure, no Redis server, no network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import date

import pytest
from fastapi.testclient import TestClient

from chat_api.agent import AgentTurn, AgentUnavailable, StreamEvent, TextDelta, TurnCompleted
from chat_api.app import Services, create_app
from chat_api.settings import Settings
from chat_api.state import MemoryState


class Clock:
    """Manually advanced wall clock (seconds)."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class RecordingAgent:
    """Answers "reply <n>" and records what it was sent. ``fail`` makes the next turns raise."""

    calls: list[tuple[str, str | None]] = field(default_factory=list)
    fail: Exception | None = None
    reply_text: str | None = None
    delay: float = 0.0
    fail_mid_stream: bool = False

    async def reply(self, text: str, previous_response_id: str | None) -> AgentTurn:
        self.calls.append((text, previous_response_id))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        n = len(self.calls)
        return AgentTurn(text=self.reply_text or f"reply {n}", response_id=f"resp-{n}")

    async def stream(self, text: str, previous_response_id: str | None) -> AsyncIterator[StreamEvent]:
        self.calls.append((text, previous_response_id))
        if self.fail and not self.fail_mid_stream:
            raise self.fail
        n = len(self.calls)
        words = (self.reply_text or f"streamed reply {n}").split(" ")
        for word in words[:-1]:
            yield TextDelta(word + " ")
        if self.fail:
            raise self.fail
        yield TextDelta(words[-1])
        yield TurnCompleted(f"resp-{n}")

    async def aclose(self) -> None:
        return None


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def state(clock: Clock) -> MemoryState:
    return MemoryState(clock=clock)


@pytest.fixture
def agent() -> RecordingAgent:
    return RecordingAgent()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        environment="local",
        agent="fake",
        allowed_origins="https://www.example.com",
        rate_limit_messages=5,
        rate_limit_window_seconds=60,
        agent_timeout_seconds=2,
    )


@pytest.fixture
def client(settings: Settings, agent: RecordingAgent, state: MemoryState) -> Iterator[TestClient]:
    services = Services(agent=agent, state=state, today=lambda: date(2026, 12, 17))
    with TestClient(create_app(settings, services)) as test_client:
        yield test_client


def unavailable() -> AgentUnavailable:
    return AgentUnavailable("APITimeoutError")
