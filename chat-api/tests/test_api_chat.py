"""The JSON chat route: sessions, validation, limits, locks and error mapping."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from pathlib import Path

import pytest
from conftest import Clock, RecordingAgent, unavailable
from fastapi.testclient import TestClient
from httpx2 import Response

from chat_api.agent import ContentFiltered
from chat_api.app import Services, create_app
from chat_api.settings import Settings
from chat_api.state import MemoryState

URL = "/api/v1/chat"


def test_first_turn_issues_a_session_and_adds_the_date_context(client: TestClient, agent: RecordingAgent) -> None:
    response = client.post(URL, json={"message": "  My sink is leaking  "})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["reply"] == "reply 1"
    assert len(body["session_id"]) == 43
    assert agent.calls == [("Current Toronto date: 2026-12-17\n\nMy sink is leaking", None)]


def test_next_turn_continues_the_conversation(client: TestClient, agent: RecordingAgent) -> None:
    session_id = client.post(URL, json={"message": "hello"}).json()["session_id"]

    response = client.post(URL, json={"session_id": session_id, "message": "tomorrow works"})

    assert response.json()["session_id"] == session_id
    assert agent.calls[1][1] == "resp-1"


@pytest.mark.parametrize("session_id", ["A" * 43, "short", "has spaces in it and is long enough to pass length", ""])
def test_unknown_or_malformed_session_ids_start_a_new_session(
    client: TestClient, agent: RecordingAgent, session_id: str
) -> None:
    response = client.post(URL, json={"session_id": session_id, "message": "hello"})

    assert response.status_code == 200
    assert response.json()["session_id"] != session_id
    assert agent.calls[0][1] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"message": ""},
        {"message": "   "},
        {"message": "\x00\x01\x02"},
        {"message": "x" * 1001},
        {"message": "hello", "website": "https://spam.example"},
        {"text": "wrong field"},
        {"message": 42},
    ],
)
def test_invalid_input_is_a_400_and_never_reaches_the_agent(
    client: TestClient, agent: RecordingAgent, payload: dict[str, object]
) -> None:
    response = client.post(URL, json=payload)

    assert response.status_code == 400
    assert response.json()["status"] == "invalid"
    assert agent.calls == []


def test_control_characters_are_removed_before_the_agent_sees_them(client: TestClient, agent: RecordingAgent) -> None:
    client.post(URL, json={"message": "leak\x07 under\x1b sink"})

    assert agent.calls[0][0].endswith("leak under sink")


def test_oversized_body_is_rejected_before_parsing(client: TestClient, agent: RecordingAgent) -> None:
    response = client.post(
        URL, content=b'{"message": "' + b"x" * 20_000 + b'"}', headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 413
    assert agent.calls == []


def test_session_rate_limit_returns_429_with_retry_after_then_recovers(client: TestClient, clock: Clock) -> None:
    session_id = client.post(URL, json={"message": "1"}).json()["session_id"]
    for _ in range(4):
        assert client.post(URL, json={"session_id": session_id, "message": "again"}).status_code == 200

    limited = client.post(URL, json={"session_id": session_id, "message": "again"})

    assert limited.status_code == 429
    assert limited.json()["status"] == "rate_limited"
    retry_after = int(limited.headers["Retry-After"])
    assert 1 <= retry_after <= 60
    assert limited.json()["retry_after_seconds"] == retry_after

    clock.advance(retry_after)
    assert client.post(URL, json={"session_id": session_id, "message": "later"}).status_code == 200


def test_client_rate_limit_applies_across_new_sessions(client: TestClient) -> None:
    statuses = [client.post(URL, json={"message": "new session each time"}).status_code for _ in range(6)]

    assert statuses == [200] * 5 + [429]


def test_a_second_turn_while_one_is_running_gets_409(client: TestClient, state: MemoryState) -> None:
    session_id = client.post(URL, json={"message": "hello"}).json()["session_id"]
    assert asyncio.run(state.acquire(session_id, 30)) is not None

    response = client.post(URL, json={"session_id": session_id, "message": "are you there?"})

    assert response.status_code == 409
    assert response.json()["status"] == "busy"


def test_agent_failure_is_a_friendly_503_and_releases_the_lock(client: TestClient, agent: RecordingAgent) -> None:
    session_id = client.post(URL, json={"message": "hello"}).json()["session_id"]
    agent.fail = unavailable()

    failed = client.post(URL, json={"session_id": session_id, "message": "next"})

    assert failed.status_code == 503
    assert failed.json() == {
        "status": "unavailable",
        "session_id": session_id,
        "reply": "Sorry, I'm having trouble right now. Please try again in a minute, or call our office.",
    }
    agent.fail = None
    retried = client.post(URL, json={"session_id": session_id, "message": "next"})
    assert retried.status_code == 200
    assert agent.calls[-1][1] == "resp-1"  # the failed turn did not move the conversation


def test_content_filter_is_a_200_asking_to_rephrase(client: TestClient, agent: RecordingAgent) -> None:
    agent.fail = ContentFiltered()

    response = client.post(URL, json={"message": "something the filter rejects"})

    assert response.status_code == 200
    assert response.json()["status"] == "filtered"


def test_slow_agent_times_out_as_unavailable(client: TestClient, agent: RecordingAgent, settings) -> None:
    settings.agent_timeout_seconds = 0.05
    agent.delay = 1

    response = client.post(URL, json={"message": "hello"})

    assert response.status_code == 503


def test_long_replies_are_capped(client: TestClient, agent: RecordingAgent) -> None:
    agent.reply_text = "y" * 5000

    assert len(client.post(URL, json={"message": "hello"}).json()["reply"]) == 4000


def test_logs_carry_metadata_but_never_the_message(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="chat_api")

    client.post(URL, json={"message": "My phone is 4165550123 and I live at 1 Main St"})

    records = [r for r in caplog.records if getattr(r, "event", "") == "chat.turn"]
    assert len(records) == 1
    assert records[0].__dict__["status"] == "ok"
    assert len(records[0].__dict__["session"]) == 8
    assert "4165550123" not in caplog.text
    assert "Main St" not in caplog.text


def test_security_headers_and_request_id(client: TestClient) -> None:
    response = client.post(URL, json={"message": "hello"}, headers={"X-Request-ID": "abc12345-req"})

    assert response.headers["X-Request-ID"] == "abc12345-req"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    response = client.post(URL, json={"message": "hello"}, headers={"X-Request-ID": "bad\nid"})

    assert response.headers["X-Request-ID"] != "bad\nid"
    assert len(response.headers["X-Request-ID"]) == 32


def test_cors_allows_only_configured_origins(client: TestClient) -> None:
    preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}

    allowed = client.options(URL, headers={"Origin": "https://www.example.com", **preflight})
    denied = client.options(URL, headers={"Origin": "https://evil.example", **preflight})

    assert allowed.headers["access-control-allow-origin"] == "https://www.example.com"
    assert "access-control-allow-origin" not in denied.headers


def test_health_and_readiness(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200


def test_readiness_fails_when_the_state_store_is_down(client: TestClient, state: MemoryState, monkeypatch) -> None:
    async def down() -> bool:
        return False

    monkeypatch.setattr(state, "ping", down)

    assert client.get("/readyz").status_code == 503
    assert client.get("/healthz").status_code == 200


def test_client_limit_uses_the_address_the_trusted_proxy_saw(client: TestClient, settings) -> None:
    settings.trusted_proxy_hops = 1

    def send(forwarded: str) -> int:
        return client.post(URL, json={"message": "hi"}, headers={"X-Forwarded-For": forwarded}).status_code

    # The client forges the left-hand entries; the ingress appends the real address on the right.
    assert [send(f"10.0.0.{n}, 203.0.113.7") for n in range(6)] == [200] * 5 + [429]
    assert send("203.0.113.8") == 200


def test_daily_turn_cap_applies_across_all_clients_until_midnight_utc(
    client: TestClient, settings, clock: Clock, agent: RecordingAgent
) -> None:
    settings.daily_turn_limit = 3
    settings.rate_limit_messages = 100
    clock.now = 1_800_000_000.0 - (1_800_000_000.0 % 86_400) + 3600  # 01:00 UTC

    settings.trusted_proxy_hops = 1

    def send(address: str) -> Response:
        return client.post(URL, json={"message": "hi"}, headers={"X-Forwarded-For": address})

    statuses = [send(f"203.0.113.{n}").status_code for n in range(3)]
    capped = send("198.51.100.1")

    assert statuses == [200, 200, 200]
    assert capped.status_code == 429
    assert capped.json()["status"] == "daily_limit"
    assert capped.json()["retry_after_seconds"] == 23 * 3600
    assert len(agent.calls) == 3

    clock.advance(23 * 3600)
    assert send("198.51.100.1").status_code == 200


def test_requests_refused_earlier_do_not_use_the_daily_cap(client: TestClient, settings, state: MemoryState) -> None:
    settings.daily_turn_limit = 3

    for _ in range(5):
        client.post(URL, json={"message": ""})

    assert client.post(URL, json={"message": "hi"}).status_code == 200


def test_info_says_whether_the_agent_is_scripted(client: TestClient, settings: Settings, agent: RecordingAgent) -> None:
    live = settings.model_copy(update={"agent": "foundry"})
    services = Services(agent=agent, state=MemoryState(), today=lambda: date(2026, 12, 17))

    assert client.get("/api/v1/info").json() == {"agent": "scripted"}
    with TestClient(create_app(live, services)) as live_client:
        assert live_client.get("/api/v1/info").json() == {"agent": "live"}


def test_static_folder_is_served_without_hiding_the_api(
    settings: Settings, agent: RecordingAgent, tmp_path: Path
) -> None:
    (tmp_path / "index.html").write_text("<title>site</title>")
    (tmp_path / "app.js").write_text("1")
    served = settings.model_copy(update={"test_client_dir": str(tmp_path)})
    services = Services(agent=agent, state=MemoryState(), today=lambda: date(2026, 12, 17))

    with TestClient(create_app(served, services)) as site:
        assert "<title>site</title>" in site.get("/").text
        assert site.get("/app.js").status_code == 200
        assert site.get("/healthz").json() == {"status": "ok"}
        assert site.get("/..%2fpyproject.toml").status_code == 404
