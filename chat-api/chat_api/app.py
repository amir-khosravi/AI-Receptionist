"""FastAPI application: routes, middleware and the per-turn flow.

One chat turn, for both the JSON and the streaming route:
validate -> resolve the session -> rate-limit (session and client) -> take the session lock
-> call the agent with the trusted date context -> save the new response id -> release the lock.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .agent import Agent, AgentUnavailable, ContentFiltered, FakeAgent, FoundryAgent, TextDelta
from .schemas import ChatRequest, ChatResponse, Health, Info, Status
from .settings import Settings
from .state import EntraCredentialProvider, MemoryState, RedisState, Session, State, new_session_id

log = logging.getLogger("chat_api")

INVALID_REPLY = "Please enter a message (up to {limit} characters)."
RATE_LIMITED_REPLY = "You're sending messages too quickly. Please wait a minute and try again."
DAILY_LIMIT_REPLY = "This demo has reached its message limit for today. Please come back tomorrow."
BUSY_REPLY = "Still working on your last message. Please wait for the answer."
FILTERED_REPLY = "Sorry, I couldn't process that. Please rephrase it, or call our office."
UNAVAILABLE_REPLY = "Sorry, I'm having trouble right now. Please try again in a minute, or call our office."

_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{32,64}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_API_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
_COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@dataclass
class Services:
    """What a request needs besides settings. Tests pass their own; otherwise built from settings."""

    agent: Agent
    state: State
    today: Callable[[], date]


def build_services(settings: Settings) -> Services:
    agent: Agent
    if settings.agent == "fake":
        agent = FakeAgent(delay_seconds=settings.fake_agent_delay_seconds)
    else:
        agent = FoundryAgent(settings.foundry_project_endpoint, settings.agent_name, settings.agent_timeout_seconds)
    state: State
    if not settings.redis_url:
        state = MemoryState()
    elif settings.redis_auth == "entra":
        provider = EntraCredentialProvider.managed_identity(settings.redis_entra_object_id)
        state = RedisState.from_url(settings.redis_url, credential_provider=provider)
    else:
        state = RedisState.from_url(settings.redis_url)
    zone = settings.zone
    return Services(agent=agent, state=state, today=lambda: datetime.now(zone).date())


def clean_message(raw: str) -> str:
    return _CONTROL.sub("", raw).strip()


def client_address(request: Request, trusted_proxy_hops: int) -> str:
    """The caller's address. Behind N trusted proxies it is the Nth X-Forwarded-For entry from the right:
    entries further left were written by the client and can be forged to dodge the per-client limit."""
    peer = request.client.host if request.client else "unknown"
    if trusted_proxy_hops == 0:
        return peer
    hops = [entry.strip() for entry in request.headers.get("x-forwarded-for", "").split(",") if entry.strip()]
    return hops[-trusted_proxy_hops] if len(hops) >= trusted_proxy_hops else peer


def client_key(request: Request, trusted_proxy_hops: int = 0) -> str:
    """A hash of the client address, so rate-limit keys in Redis hold no IP addresses."""
    return hashlib.sha256(client_address(request, trusted_proxy_hops).encode()).hexdigest()[:24]


def _body(status: Status, reply: str, http_status: int, session_id: str | None = None, **extra: int) -> JSONResponse:
    payload = ChatResponse(status=status, reply=reply, session_id=session_id, **extra)
    response = JSONResponse(payload.model_dump(exclude_none=True), status_code=http_status)
    if "retry_after_seconds" in extra:
        response.headers["Retry-After"] = str(extra["retry_after_seconds"])
    return response


@dataclass
class _Turn:
    session: Session
    is_new: bool
    lock_token: str
    text: str
    started: float


def create_app(settings: Settings, services: Services | None = None, extra_routes: APIRouter | None = None) -> FastAPI:
    """``extra_routes`` lets the local demo (``demo/``) add its own; the deployed service has none."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = services is None
        app.state.services = services or build_services(settings)
        try:
            yield
        finally:
            if owned:
                await app.state.services.agent.aclose()
                await app.state.services.state.aclose()

    public_docs = settings.environment != "prod"
    app = FastAPI(
        title="AI Receptionist chat API",
        version="1",
        lifespan=lifespan,
        docs_url="/docs" if public_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if public_docs else None,
    )

    if settings.origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID", "Retry-After"],
            allow_credentials=False,
            max_age=600,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        supplied = request.headers.get("x-request-id", "")
        request_id = supplied if _REQUEST_ID.fullmatch(supplied) else uuid.uuid4().hex
        request.state.request_id = request_id
        is_api = request.url.path.startswith("/api/")
        response: Response
        if request.method == "POST" and is_api:
            length = request.headers.get("content-length")
            if length is None or not length.isdigit():
                response = _body("invalid", "A Content-Length header is required.", 411)
            elif int(length) > settings.max_body_bytes:
                response = _body("invalid", INVALID_REPLY.format(limit=settings.max_message_chars), 413)
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers.update(_COMMON_HEADERS)
        if is_api or request.url.path in ("/healthz", "/readyz"):
            response.headers.update(_API_HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _body("invalid", INVALID_REPLY.format(limit=settings.max_message_chars), 400)

    def services_of(request: Request) -> Services:
        svc: Services = request.app.state.services
        return svc

    async def begin(request: Request, body: ChatRequest) -> _Turn | JSONResponse:
        started = time.perf_counter()
        svc = services_of(request)
        message = clean_message(body.message)
        if not message or len(message) > settings.max_message_chars or body.website:
            return _body("invalid", INVALID_REPLY.format(limit=settings.max_message_chars), 400)

        # Only ids this server issued and still holds are accepted; anything else starts a new session,
        # so a client cannot choose its own id or resume someone else's expired one.
        session: Session | None = None
        if body.session_id and _SESSION_ID.fullmatch(body.session_id):
            session = await svc.state.get_session(body.session_id)
        is_new = session is None
        if session is None:
            session = Session(id=new_session_id())

        for key in (f"session:{session.id}", f"client:{client_key(request, settings.trusted_proxy_hops)}"):
            decision = await svc.state.hit(key, settings.rate_limit_messages, settings.rate_limit_window_seconds)
            if not decision.allowed:
                _log_turn(request, session.id, "rate_limited", started)
                return _body(
                    "rate_limited",
                    RATE_LIMITED_REPLY,
                    429,
                    session.id,
                    retry_after_seconds=decision.retry_after_seconds,
                )

        # Counted last, so requests refused above do not use up the day's budget.
        if settings.daily_turn_limit:
            decision = await svc.state.hit("global:turns", settings.daily_turn_limit, 86_400)
            if not decision.allowed:
                _log_turn(request, session.id, "daily_limit", started)
                return _body(
                    "daily_limit",
                    DAILY_LIMIT_REPLY,
                    429,
                    session.id,
                    retry_after_seconds=decision.retry_after_seconds,
                )

        token = await svc.state.acquire(session.id, settings.session_lock_seconds)
        if token is None:
            _log_turn(request, session.id, "busy", started)
            return _body("busy", BUSY_REPLY, 409, session.id)

        dated = f"Current {settings.place_label} date: {svc.today().isoformat()}\n\n{message}"
        return _Turn(session=session, is_new=is_new, lock_token=token, text=dated, started=started)

    @app.post("/api/v1/chat", response_model=ChatResponse, responses={400: {}, 409: {}, 429: {}, 503: {}})
    async def chat(request: Request, body: ChatRequest) -> JSONResponse:
        turn = await begin(request, body)
        if isinstance(turn, JSONResponse):
            return turn
        svc = services_of(request)
        sid = turn.session.id
        try:
            async with asyncio.timeout(settings.agent_timeout_seconds):
                result = await svc.agent.reply(turn.text, turn.session.previous_response_id)
            await svc.state.save_session(Session(sid, result.response_id), settings.session_ttl_seconds)
        except ContentFiltered:
            _log_turn(request, sid, "filtered", turn.started)
            return _body("filtered", FILTERED_REPLY, 200, sid)
        except (AgentUnavailable, TimeoutError) as exc:
            _log_turn(request, sid, "unavailable", turn.started, error=type(exc).__name__)
            return _body("unavailable", UNAVAILABLE_REPLY, 503, sid)
        finally:
            await svc.state.release(sid, turn.lock_token)
        _log_turn(request, sid, "ok", turn.started, new_session=turn.is_new)
        return _body("ok", result.text[: settings.max_reply_chars] or UNAVAILABLE_REPLY, 200, sid)

    @app.post(
        "/api/v1/chat/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}, 400: {}, 409: {}, 429: {}},
    )
    async def chat_stream(request: Request, body: ChatRequest) -> Response:
        turn = await begin(request, body)
        if isinstance(turn, JSONResponse):
            return turn
        svc = services_of(request)

        async def events() -> AsyncIterator[str]:
            sid = turn.session.id
            outcome, error = "unavailable", ""
            sent = 0
            try:
                yield _sse("session", {"session_id": sid})
                completed: str | None = None
                async for event in svc.agent.stream(turn.text, turn.session.previous_response_id):
                    if isinstance(event, TextDelta):
                        piece = event.text[: settings.max_reply_chars - sent]
                        if piece:
                            sent += len(piece)
                            yield _sse("delta", {"text": piece})
                    else:
                        completed = event.response_id
                if completed is None:
                    raise AgentUnavailable("no completion")
                await svc.state.save_session(Session(sid, completed), settings.session_ttl_seconds)
                outcome = "ok"
                yield _sse("done", {"status": "ok"})
            except ContentFiltered:
                outcome = "filtered"
                yield _sse("error", {"status": "filtered", "reply": FILTERED_REPLY})
            except AgentUnavailable as exc:
                error = type(exc).__name__
                yield _sse("error", {"status": "unavailable", "reply": UNAVAILABLE_REPLY})
            finally:
                await svc.state.release(sid, turn.lock_token)
                _log_turn(request, sid, outcome, turn.started, mode="stream", error=error, new_session=turn.is_new)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/info", response_model=Info)
    async def info() -> Info:
        """Lets the page say when replies are scripted instead of coming from the live agent."""
        return Info(agent="scripted" if settings.agent == "fake" else "live")

    @app.get("/healthz", response_model=Health, include_in_schema=False)
    async def healthz() -> Health:
        """Liveness: the process answers. Never checks dependencies, so a Redis blip does not restart replicas."""
        return Health(status="ok")

    @app.get("/readyz", response_model=Health, include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: state store reachable. A replica that cannot reach Redis gets no traffic."""
        ready = await services_of(request).state.ping()
        return JSONResponse(Health(status="ok" if ready else "unavailable").model_dump(), 200 if ready else 503)

    if extra_routes:
        app.include_router(extra_routes)

    if settings.test_client_dir:
        # Last, because it answers every path the routes above did not.
        app.mount("/", StaticFiles(directory=settings.test_client_dir, html=True), name="site")

    return app


def _sse(event: str, data: dict[str, str]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _log_turn(
    request: Request,
    session_id: str,
    status: str,
    started: float,
    *,
    mode: str = "reply",
    error: str = "",
    new_session: bool = False,
) -> None:
    log.info(
        "chat turn",
        extra={
            "event": "chat.turn",
            "request_id": getattr(request.state, "request_id", ""),
            "session": session_id[:8],
            "status": status,
            "mode": mode,
            "ms": int((time.perf_counter() - started) * 1000),
            "new_session": new_session,
            "error": error,
        },
    )
