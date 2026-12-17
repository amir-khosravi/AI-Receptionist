"""The streaming route: Server-Sent Events, same checks as the JSON route."""

from __future__ import annotations

import json

from conftest import RecordingAgent, unavailable
from fastapi.testclient import TestClient

from chat_api.agent import ContentFiltered

URL = "/api/v1/chat/stream"


def events(response) -> list[tuple[str, dict[str, str]]]:
    parsed = []
    for block in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append((lines["event"], json.loads(lines["data"])))
    return parsed


def test_stream_sends_session_then_deltas_then_done(client: TestClient, agent: RecordingAgent) -> None:
    response = client.post(URL, json={"message": "My sink is leaking"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    stream = events(response)
    assert stream[0][0] == "session"
    assert [e for e, _ in stream[1:]] == ["delta", "delta", "delta", "done"]
    assert "".join(d["text"] for e, d in stream if e == "delta") == "streamed reply 1"
    assert agent.calls[0][0].startswith("Current Toronto date: 2026-12-17")


def test_stream_saves_the_session_for_the_next_turn(client: TestClient, agent: RecordingAgent) -> None:
    session_id = events(client.post(URL, json={"message": "hello"}))[0][1]["session_id"]

    client.post(URL, json={"session_id": session_id, "message": "next"})

    assert agent.calls[1][1] == "resp-1"


def test_failure_mid_stream_ends_with_an_error_event_and_keeps_the_old_turn(
    client: TestClient, agent: RecordingAgent
) -> None:
    session_id = events(client.post(URL, json={"message": "hello"}))[0][1]["session_id"]
    agent.fail, agent.fail_mid_stream = unavailable(), True

    stream = events(client.post(URL, json={"session_id": session_id, "message": "next"}))

    assert stream[-1] == (
        "error",
        {
            "status": "unavailable",
            "reply": "Sorry, I'm having trouble right now. Please try again in a minute, or call our office.",
        },
    )
    agent.fail = None
    client.post(URL, json={"session_id": session_id, "message": "again"})
    assert agent.calls[-1][1] == "resp-1"


def test_content_filter_in_a_stream(client: TestClient, agent: RecordingAgent) -> None:
    agent.fail = ContentFiltered()

    assert events(client.post(URL, json={"message": "hello"}))[-1][1]["status"] == "filtered"


def test_checks_before_streaming_return_plain_json(client: TestClient) -> None:
    response = client.post(URL, json={"message": ""})

    assert response.status_code == 400
    assert response.headers["content-type"] == "application/json"


def test_streamed_reply_is_capped(client: TestClient, agent: RecordingAgent) -> None:
    agent.reply_text = " ".join(["word"] * 2000)

    stream = events(client.post(URL, json={"message": "hello"}))

    assert len("".join(d["text"] for e, d in stream if e == "delta")) == 4000
    assert stream[-1][0] == "done"
