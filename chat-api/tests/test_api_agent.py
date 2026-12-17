"""Agent adapters: the Foundry stream mapping and the scripted local agent."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest

from chat_api.agent import AgentUnavailable, ContentFiltered, FakeAgent, FoundryAgent, TextDelta, TurnCompleted

ENDPOINT = "https://example.services.ai.azure.com/api/projects/receptionist"


class StubResponses:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result, self.error = result, error
        self.requests: list[dict[str, Any]] = []

    async def create(self, **request: Any) -> Any:
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.result


async def as_stream(events: list[Any]) -> AsyncIterator[Any]:
    for event in events:
        yield event


def foundry(responses: StubResponses) -> FoundryAgent:
    agent = FoundryAgent(ENDPOINT, "Plumbing-Service-Coordinator", timeout_seconds=5)
    agent._client = SimpleNamespace(responses=responses)  # type: ignore[assignment]
    return agent


def bad_request(code: str) -> openai.BadRequestError:
    response = httpx2.Response(400, request=httpx2.Request("POST", ENDPOINT))
    return openai.BadRequestError("rejected", response=response, body={"code": code, "message": "rejected"})


async def collect(agent: FoundryAgent, previous: str | None = None) -> list[Any]:
    return [event async for event in agent.stream("hi", previous)]


def test_reply_sends_the_agent_reference_and_chains_the_previous_response() -> None:
    responses = StubResponses(result=SimpleNamespace(id="resp-2", output_text="  Hello  "))

    turn = asyncio.run(foundry(responses).reply("hi", "resp-1"))

    assert (turn.text, turn.response_id) == ("Hello", "resp-2")
    request = responses.requests[0]
    assert request["previous_response_id"] == "resp-1"
    assert request["extra_body"]["agent_reference"] == {
        "name": "Plumbing-Service-Coordinator",
        "type": "agent_reference",
    }


@pytest.mark.parametrize(
    ("error", "mapped"), [(bad_request("content_filter"), ContentFiltered), (bad_request("x"), AgentUnavailable)]
)
def test_reply_maps_provider_errors(error: Exception, mapped: type[Exception]) -> None:
    with pytest.raises(mapped):
        asyncio.run(foundry(StubResponses(error=error)).reply("hi", None))


def test_stream_maps_deltas_and_completion() -> None:
    events = [
        SimpleNamespace(type="response.created"),
        SimpleNamespace(type="response.output_text.delta", delta="Hel"),
        SimpleNamespace(type="response.output_text.delta", delta="lo"),
        SimpleNamespace(type="response.completed", response=SimpleNamespace(id="resp-9")),
    ]
    responses = StubResponses(result=as_stream(events))

    assert asyncio.run(collect(foundry(responses))) == [TextDelta("Hel"), TextDelta("lo"), TurnCompleted("resp-9")]
    assert responses.requests[0]["stream"] is True
    assert "previous_response_id" not in responses.requests[0]


@pytest.mark.parametrize(
    ("event", "mapped"),
    [
        (SimpleNamespace(type="error", code="content_filter", message="blocked"), ContentFiltered),
        (SimpleNamespace(type="error", code="server_error", message="boom"), AgentUnavailable),
        (
            SimpleNamespace(
                type="response.failed",
                response=SimpleNamespace(error=SimpleNamespace(code="content_filter", message="")),
            ),
            ContentFiltered,
        ),
        (SimpleNamespace(type="response.incomplete", response=SimpleNamespace(error=None)), AgentUnavailable),
    ],
)
def test_stream_maps_failure_events(event: Any, mapped: type[Exception]) -> None:
    with pytest.raises(mapped):
        asyncio.run(collect(foundry(StubResponses(result=as_stream([event])))))


def test_stream_without_completion_is_unavailable() -> None:
    events = [SimpleNamespace(type="response.output_text.delta", delta="Hel")]

    with pytest.raises(AgentUnavailable):
        asyncio.run(collect(foundry(StubResponses(result=as_stream(events)))))


def test_fake_agent_walks_its_script_and_reaches_a_tracking_reference() -> None:
    async def scenario() -> list[str]:
        agent, previous, replies = FakeAgent(), None, []
        for _ in range(5):
            turn = await agent.reply("x", previous)
            replies.append(turn.text)
            previous = turn.response_id
        return replies

    replies = asyncio.run(scenario())

    assert "NX-FAKE0001" in replies[2]
    assert replies[3] == replies[4]


def test_fake_agent_stream_rebuilds_the_reply() -> None:
    async def scenario() -> tuple[str, list[Any]]:
        agent = FakeAgent()
        events = [e async for e in agent.stream("x", None)]
        return (await agent.reply("x", None)).text, events

    text, events = asyncio.run(scenario())

    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == text
    assert events[-1] == TurnCompleted("fake-0")
