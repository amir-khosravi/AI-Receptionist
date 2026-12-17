"""The conversational agent behind the chat, as a small async interface.

``FoundryAgent`` calls the published Foundry agent through the Responses API with the
service's Entra identity. ``FakeAgent`` is a scripted stand-in for local and frontend work.
Both report failures as ``AgentUnavailable`` or ``ContentFiltered`` so the API maps them the same way.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol


class AgentError(Exception):
    """Base for failures the API turns into a friendly reply."""


class AgentUnavailable(AgentError):
    """The agent could not answer: network, throttling, timeout, server error."""


class ContentFiltered(AgentError):
    """The model provider's content filter rejected the turn."""


@dataclass(frozen=True, slots=True)
class AgentTurn:
    text: str
    response_id: str


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    response_id: str


StreamEvent = TextDelta | TurnCompleted


class Agent(Protocol):
    async def reply(self, text: str, previous_response_id: str | None) -> AgentTurn: ...

    def stream(self, text: str, previous_response_id: str | None) -> AsyncIterator[StreamEvent]: ...

    async def aclose(self) -> None: ...


def _is_content_filter(code: object, message: object) -> bool:
    return code == "content_filter" or "content_filter" in str(message)


class FoundryAgent:
    """The published Foundry agent, reached with ``DefaultAzureCredential`` (managed identity in Azure)."""

    def __init__(self, endpoint: str, agent_name: str, timeout_seconds: float) -> None:
        from azure.ai.projects.aio import AIProjectClient
        from azure.identity.aio import DefaultAzureCredential

        self._agent_name = agent_name
        self._credential = DefaultAzureCredential()
        self._project = AIProjectClient(endpoint=endpoint, credential=self._credential)
        # One retry: the browser is waiting, and a second failure is better reported than hidden.
        self._client = self._project.get_openai_client(timeout=timeout_seconds, max_retries=1)

    def _request(self, text: str, previous_response_id: str | None) -> dict[str, Any]:
        request: dict[str, Any] = {
            "input": [{"role": "user", "content": text}],
            "extra_body": {"agent_reference": {"name": self._agent_name, "type": "agent_reference"}},
        }
        if previous_response_id:
            request["previous_response_id"] = previous_response_id
        return request

    async def reply(self, text: str, previous_response_id: str | None) -> AgentTurn:
        import openai

        try:
            response = await self._client.responses.create(**self._request(text, previous_response_id))
        except openai.BadRequestError as exc:
            if _is_content_filter(exc.code, exc.message):
                raise ContentFiltered from exc
            raise AgentUnavailable(type(exc).__name__) from exc
        except openai.OpenAIError as exc:
            raise AgentUnavailable(type(exc).__name__) from exc
        return AgentTurn(text=(response.output_text or "").strip(), response_id=response.id)

    async def stream(self, text: str, previous_response_id: str | None) -> AsyncIterator[StreamEvent]:
        import openai

        try:
            events = await self._client.responses.create(**self._request(text, previous_response_id), stream=True)
            async for event in events:
                if event.type == "response.output_text.delta":
                    yield TextDelta(event.delta)
                elif event.type == "response.completed":
                    yield TurnCompleted(event.response.id)
                    return
                elif event.type == "error":
                    if _is_content_filter(event.code, event.message):
                        raise ContentFiltered
                    raise AgentUnavailable(f"stream error {event.code}")
                elif event.type in ("response.failed", "response.incomplete"):
                    error = event.response.error
                    if error is not None and _is_content_filter(error.code, error.message):
                        raise ContentFiltered
                    raise AgentUnavailable(event.type)
        except openai.BadRequestError as exc:
            if _is_content_filter(exc.code, exc.message):
                raise ContentFiltered from exc
            raise AgentUnavailable(type(exc).__name__) from exc
        except openai.OpenAIError as exc:
            raise AgentUnavailable(type(exc).__name__) from exc
        raise AgentUnavailable("stream ended without response.completed")

    async def aclose(self) -> None:
        await self._client.close()
        await self._project.close()
        await self._credential.close()


_FAKE_SCRIPT = (
    "Hi, I'm the Nexroza Plumbing assistant. Before anything else: is there water spreading, "
    "a smell of gas, or no water at all in the home?",
    "Thanks. What is your name, the service address, and a phone number we can text?",
    "Got it. I've submitted your request. Your tracking reference is NX-FAKE0001. "
    "A technician will be contacted and you'll get a text when a time is proposed.",
    "This is the local test agent, so nothing was booked. Ask the real agent in a dev environment.",
)


class FakeAgent:
    """Scripted replies for local and frontend development. No network, nothing is booked."""

    def __init__(self, delay_seconds: float = 0.0) -> None:
        self._delay = delay_seconds

    @staticmethod
    def _turn(previous_response_id: str | None) -> int:
        if previous_response_id and previous_response_id.startswith("fake-"):
            return int(previous_response_id.removeprefix("fake-")) + 1
        return 0

    async def reply(self, text: str, previous_response_id: str | None) -> AgentTurn:
        turn = self._turn(previous_response_id)
        return AgentTurn(text=_FAKE_SCRIPT[min(turn, len(_FAKE_SCRIPT) - 1)], response_id=f"fake-{turn}")

    async def stream(self, text: str, previous_response_id: str | None) -> AsyncIterator[StreamEvent]:
        result = await self.reply(text, previous_response_id)
        words = result.text.split(" ")
        for index, word in enumerate(words):
            if self._delay:
                await asyncio.sleep(self._delay)
            yield TextDelta(word if index == len(words) - 1 else word + " ")
        yield TurnCompleted(result.response_id)

    async def aclose(self) -> None:
        return None
