"""Conversation sessions, per-session locks and rate limits.

The API keeps no state in process memory in dev and prod: everything lives in Redis with a
TTL, so any replica can serve any request and a restart loses nothing. ``MemoryState`` has the
same behaviour for unit tests and single-process local runs; the contract tests run against both.
"""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis
from redis.credentials import CredentialProvider

Clock = Callable[[], float]

SESSION_PREFIX = "chat:session:"
LOCK_PREFIX = "chat:lock:"
RATE_PREFIX = "chat:rate:"

# Deletes the lock only if this caller still owns it, so a lock that expired and was taken by
# another request is never released by the slow first one.
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


def new_session_id() -> str:
    """256 random bits, URL-safe: 43 characters."""
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    previous_response_id: str | None = None


@dataclass(frozen=True, slots=True)
class RateDecision:
    allowed: bool
    retry_after_seconds: int = 0


class State(Protocol):
    async def get_session(self, session_id: str) -> Session | None: ...

    async def save_session(self, session: Session, ttl_seconds: int) -> None: ...

    async def acquire(self, session_id: str, ttl_seconds: int) -> str | None:
        """Take the session's turn lock; returns a token, or None if another turn holds it."""
        ...

    async def release(self, session_id: str, token: str) -> None: ...

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateDecision:
        """Count one request against ``key`` in the current fixed window."""
        ...

    async def ping(self) -> bool: ...

    async def aclose(self) -> None: ...


class RedisState:
    """Redis-backed state. All keys carry a TTL; nothing needs cleaning up."""

    def __init__(self, redis: Redis, clock: Clock = time.time) -> None:
        self._redis = redis
        self._clock = clock
        self._release = redis.register_script(_RELEASE)

    @classmethod
    def from_url(
        cls, url: str, clock: Clock = time.time, credential_provider: CredentialProvider | None = None
    ) -> RedisState:
        redis = Redis.from_url(
            url,
            decode_responses=True,
            socket_timeout=5,
            health_check_interval=30,
            credential_provider=credential_provider,
        )
        return cls(redis, clock=clock)

    async def get_session(self, session_id: str) -> Session | None:
        raw = await self._redis.get(SESSION_PREFIX + session_id)
        if raw is None:
            return None
        data = json.loads(raw)
        return Session(id=session_id, previous_response_id=data.get("previous_response_id"))

    async def save_session(self, session: Session, ttl_seconds: int) -> None:
        payload = json.dumps({"previous_response_id": session.previous_response_id})
        await self._redis.set(SESSION_PREFIX + session.id, payload, ex=ttl_seconds)

    async def acquire(self, session_id: str, ttl_seconds: int) -> str | None:
        token = secrets.token_hex(16)
        taken = await self._redis.set(LOCK_PREFIX + session_id, token, nx=True, ex=ttl_seconds)
        return token if taken else None

    async def release(self, session_id: str, token: str) -> None:
        await self._release(keys=[LOCK_PREFIX + session_id], args=[token])

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateDecision:
        now = self._clock()
        window = int(now // window_seconds)
        redis_key = f"{RATE_PREFIX}{key}:{window}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(redis_key)
            pipe.expire(redis_key, window_seconds + 1)
            count, _ = await pipe.execute()
        if int(count) > limit:
            return RateDecision(False, _retry_after(now, window, window_seconds))
        return RateDecision(True)

    async def ping(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except Exception:  # readiness probe: any failure means not ready
            return False

    async def aclose(self) -> None:
        await self._redis.aclose()


class MemoryState:
    """In-process state with the same semantics. One process only: tests and local runs."""

    def __init__(self, clock: Clock = time.time) -> None:
        self._clock = clock
        self._values: dict[str, tuple[str, float]] = {}  # key -> (value, expires at)
        self._counts: dict[str, tuple[int, float]] = {}

    def _get(self, key: str) -> str | None:
        item = self._values.get(key)
        if item is None or item[1] <= self._clock():
            self._values.pop(key, None)
            return None
        return item[0]

    async def get_session(self, session_id: str) -> Session | None:
        raw = self._get(SESSION_PREFIX + session_id)
        if raw is None:
            return None
        return Session(id=session_id, previous_response_id=json.loads(raw).get("previous_response_id"))

    async def save_session(self, session: Session, ttl_seconds: int) -> None:
        payload = json.dumps({"previous_response_id": session.previous_response_id})
        self._values[SESSION_PREFIX + session.id] = (payload, self._clock() + ttl_seconds)

    async def acquire(self, session_id: str, ttl_seconds: int) -> str | None:
        key = LOCK_PREFIX + session_id
        if self._get(key) is not None:
            return None
        token = secrets.token_hex(16)
        self._values[key] = (token, self._clock() + ttl_seconds)
        return token

    async def release(self, session_id: str, token: str) -> None:
        key = LOCK_PREFIX + session_id
        if self._get(key) == token:
            del self._values[key]

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateDecision:
        now = self._clock()
        window = int(now // window_seconds)
        bucket = f"{RATE_PREFIX}{key}:{window}"
        count = self._counts.get(bucket, (0, 0.0))[0] + 1
        self._counts[bucket] = (count, now + window_seconds + 1)
        self._counts = {k: v for k, v in self._counts.items() if v[1] > now}
        if count > limit:
            return RateDecision(False, _retry_after(now, window, window_seconds))
        return RateDecision(True)

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


TokenSource = Callable[[], Awaitable[tuple[str, int]]]
"""Returns an access token and its expiry as a Unix time."""

REDIS_SCOPE = "https://redis.azure.com/.default"


class EntraCredentialProvider(CredentialProvider):
    """Redis AUTH with a Microsoft Entra token: user name = the identity's object id, password = the token.

    The token is cached and refreshed five minutes before it expires. Every new connection
    authenticates with a current token; a connection whose token expires is closed by the
    server and redis-py reconnects with a fresh one.
    """

    REFRESH_MARGIN_SECONDS = 300

    def __init__(self, object_id: str, token_source: TokenSource, clock: Clock = time.time) -> None:
        self._object_id = object_id
        self._token_source = token_source
        self._clock = clock
        self._token = ""
        self._expires_on = 0.0
        self._lock = asyncio.Lock()

    @classmethod
    def managed_identity(cls, object_id: str) -> EntraCredentialProvider:
        from azure.identity.aio import DefaultAzureCredential

        credential = DefaultAzureCredential()

        async def fetch() -> tuple[str, int]:
            token = await credential.get_token(REDIS_SCOPE)
            return token.token, token.expires_on

        return cls(object_id, fetch)

    def get_credentials(self) -> tuple[str, str]:
        raise NotImplementedError("Entra tokens are fetched asynchronously; use redis.asyncio")

    async def get_credentials_async(self) -> tuple[str, str]:
        async with self._lock:
            if self._clock() >= self._expires_on - self.REFRESH_MARGIN_SECONDS:
                self._token, expires_on = await self._token_source()
                self._expires_on = float(expires_on)
        return self._object_id, self._token


def _retry_after(now: float, window: int, window_seconds: int) -> int:
    return max(1, math.ceil((window + 1) * window_seconds - now))
