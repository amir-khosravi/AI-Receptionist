"""One contract for both state stores: the in-memory one and Redis (fakeredis, Lua included)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine
from typing import Any

import fakeredis
import pytest
from conftest import Clock

from chat_api.state import MemoryState, RedisState, Session, State, new_session_id


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


REDIS_URL = os.environ.get("REDIS_TEST_URL", "")


@pytest.fixture(
    params=[
        "memory",
        "fakeredis",
        pytest.param(
            "redis",
            marks=[
                pytest.mark.integration,
                pytest.mark.skipif(not REDIS_URL, reason="REDIS_TEST_URL is not set"),
            ],
        ),
    ]
)
def make_state(request: pytest.FixtureRequest) -> Callable[[Clock], State]:
    def build(clock: Clock) -> State:
        if request.param == "memory":
            return MemoryState(clock=clock)
        if request.param == "fakeredis":
            return RedisState(fakeredis.FakeAsyncRedis(decode_responses=True), clock=clock)
        # A real server: each test gets fresh key names, so no flush is needed.
        return RedisState.from_url(REDIS_URL, clock=clock)

    return build


def test_session_round_trip(make_state: Callable[[Clock], State]) -> None:
    async def scenario() -> None:
        state = make_state(Clock())
        session = Session(id=new_session_id(), previous_response_id="resp-1")
        assert await state.get_session(session.id) is None
        await state.save_session(session, 3600)
        assert await state.get_session(session.id) == session

    run(scenario())


def test_lock_is_exclusive_and_only_its_owner_releases_it(make_state: Callable[[Clock], State]) -> None:
    async def scenario() -> None:
        state = make_state(Clock())
        s1, s2 = new_session_id(), new_session_id()
        token = await state.acquire(s1, 30)
        assert token is not None
        assert await state.acquire(s1, 30) is None
        assert await state.acquire(s2, 30) is not None

        await state.release(s1, "someone-else")
        assert await state.acquire(s1, 30) is None

        await state.release(s1, token)
        assert await state.acquire(s1, 30) is not None

    run(scenario())


def test_rate_limit_counts_within_a_window_and_resets_in_the_next(make_state: Callable[[Clock], State]) -> None:
    async def scenario() -> None:
        clock = Clock(start=6000.0)  # the start of a 60 s window
        state = make_state(clock)
        a, b = f"client:{new_session_id()}", f"client:{new_session_id()}"
        decisions = [await state.hit(a, 3, 60) for _ in range(4)]
        assert [d.allowed for d in decisions] == [True, True, True, False]
        assert decisions[-1].retry_after_seconds == 60

        assert (await state.hit(b, 3, 60)).allowed  # keys are independent

        clock.advance(45)
        assert (await state.hit(a, 3, 60)).retry_after_seconds == 15
        clock.advance(15)
        assert (await state.hit(a, 3, 60)).allowed

    run(scenario())


def test_memory_state_expires_sessions_and_locks() -> None:
    async def scenario() -> None:
        clock = Clock()
        state = MemoryState(clock=clock)
        await state.save_session(Session(id="s1"), 60)
        await state.acquire("s1", 30)
        clock.advance(61)
        assert await state.get_session("s1") is None
        assert await state.acquire("s1", 30) is not None

    run(scenario())


def test_redis_keys_all_carry_a_ttl() -> None:
    async def scenario() -> None:
        redis = fakeredis.FakeAsyncRedis(decode_responses=True)
        state = RedisState(redis, clock=Clock())
        await state.save_session(Session(id="s1"), 3600)
        await state.acquire("s1", 30)
        await state.hit("client:a", 3, 60)
        keys = await redis.keys("*")
        assert len(keys) == 3
        for key in keys:
            assert 0 < await redis.ttl(key) <= 3600
        assert await state.ping()

    run(scenario())
