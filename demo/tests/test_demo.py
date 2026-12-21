"""The local demo end to end, over HTTP: chat, technician's text, calendar and confirmation."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_demo.app import create
from local_demo.receptionist import SAMPLE_DETAILS, find_day, find_service, find_window
from local_demo.world import World
from receptionist.util import TORONTO_TZ

# Monday 2026-12-21, 10:00 in Toronto
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=TORONTO_TZ).astimezone(UTC)


class Visitor:
    """Someone using the page: talks in the chat and picks up the technicians' phones."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.session: str | None = None

    def say(self, message: str) -> str:
        response = self.client.post("/api/v1/chat", json={"session_id": self.session, "message": message})
        assert response.status_code == 200, response.text
        self.session = response.json()["session_id"]
        return str(response.json()["reply"])

    def text(self, technician: str, body: str) -> dict[str, Any]:
        response = self.client.post("/api/demo/technician-reply", json={"technician_id": technician, "body": body})
        return dict(response.json())

    @property
    def state(self) -> dict[str, Any]:
        return dict(self.client.get("/api/demo/state").json())

    def submit(self, issue: str = "My water heater is dripping", when: str = "Tomorrow after 4 PM") -> str:
        self.say(issue)
        self.say("None of those")
        self.say(SAMPLE_DETAILS)
        self.say(when)
        return self.say("Yes, text me")


@pytest.fixture
def visitor() -> Any:
    with TestClient(create(World(lambda: NOW), word_delay=0)) as client:
        yield Visitor(client)


def technician(state: dict[str, Any], name: str) -> dict[str, Any]:
    return next(t for t in state["technicians"] if t["name"] == name)


def kinds(state: dict[str, Any], name: str) -> list[str]:
    return [e["kind"] for e in technician(state, name)["events"] if e["kind"] != "busy"]


def test_a_booking_from_first_message_to_calendar(visitor: Visitor) -> None:
    reply = visitor.submit()

    assert "NX-" in reply and "nothing is booked yet" in reply
    state = visitor.state
    assert state["request"]["status"] == "awaiting_technician"
    assert technician(state, "Michael")["awaiting_reply"]
    offer = state["texts"][0]
    assert offer["party"] == "tech_michael"
    assert "Water heaters in M1B on Tue Dec 22 between 4:00 PM and 8:00 PM" in offer["body"]
    assert "Sam" not in offer["body"]

    state = visitor.text("tech_michael", "I can do 5:30 PM")
    assert kinds(state, "Michael") == ["hold"]
    assert state["texts"][-1]["party"] == "customer"

    assert "Tuesday December 22 at 5:30 PM" in visitor.say("Any update?")
    assert visitor.say("Yes, book it").startswith("Done. Michael")
    state = visitor.state
    assert state["request"]["status"] == "confirmed"
    assert kinds(state, "Michael") == ["booked"]


def test_a_decline_moves_on_to_the_next_technician(visitor: Visitor) -> None:
    visitor.submit()

    state = visitor.text("tech_michael", "NO")

    assert not technician(state, "Michael")["awaiting_reply"]
    assert technician(state, "John")["awaiting_reply"]


def test_an_unanswered_text_times_out(visitor: Visitor) -> None:
    visitor.submit()

    state = visitor.client.post("/api/demo/skip", json={"minutes": 31}).json()

    assert technician(state, "John")["awaiting_reply"]


def test_an_unclear_reply_is_asked_about(visitor: Visitor) -> None:
    visitor.submit()

    state = visitor.text("tech_michael", "maybe later")

    assert "Reply YES" in state["texts"][-1]["body"]
    assert state["request"]["status"] == "awaiting_technician"


def test_an_emergency_texts_two_technicians(visitor: Visitor) -> None:
    assert "main water valve" in visitor.say("A pipe has burst")
    visitor.say(SAMPLE_DETAILS)
    visitor.say("today any time")
    visitor.say("Yes")

    offers = [t for t in visitor.state["texts"] if t["body"].startswith("URGENT")]
    assert len(offers) == 2


def test_gas_stops_the_booking_until_the_visitor_is_safe(visitor: Visitor) -> None:
    assert "leave the building" in visitor.say("I smell gas near the water heater")
    assert "leave the building" in visitor.say("Tomorrow after 4 PM")
    assert "I need your" in visitor.say("I'm outside and safe")


def test_nobody_available_then_another_time(visitor: Visitor) -> None:
    assert "Nobody is available" in visitor.submit("My drain is blocked", "Sunday morning")

    assert "asked a technician" in visitor.say("Tomorrow morning")
    assert technician(visitor.state, "Sara")["awaiting_reply"]


def test_declining_a_time_then_cancelling(visitor: Visitor) -> None:
    visitor.submit()
    visitor.text("tech_michael", "YES")
    visitor.say("Any update?")

    assert "released" in visitor.say("No, ask for another time")
    assert kinds(visitor.state, "Michael") == []
    visitor.say("Cancel it")
    assert "cancelled" in visitor.say("Yes, cancel")
    assert visitor.state["request"]["status"] == "cancelled"


def test_status_needs_the_right_phone(visitor: Visitor) -> None:
    reference = next(w.strip(".") for w in visitor.submit().split() if w.startswith("NX-"))
    visitor.session = None

    assert "couldn't find" in visitor.say(f"Status of {reference}? My phone ends in 0000")
    assert "waiting for a technician" in visitor.say(f"Status of {reference}? My phone ends in 0177")


def test_reset_clears_the_demo(visitor: Visitor) -> None:
    visitor.submit()

    state = visitor.client.post("/api/demo/reset").json()

    assert state["request"] is None and state["texts"] == []


def test_the_page_can_tell_that_replies_are_scripted(visitor: Visitor) -> None:
    assert visitor.client.get("/api/v1/info").json() == {"agent": "scripted"}


def test_streaming_rebuilds_the_reply(visitor: Visitor) -> None:
    body = visitor.client.post("/api/v1/chat/stream", json={"message": "hello"}).text

    pieces = [json.loads(line[6:]) for line in body.splitlines() if line.startswith('data: {"text"')]
    assert "".join(p["text"] for p in pieces).startswith("What needs fixing?")


@pytest.mark.parametrize(
    ("text", "service"),
    [
        ("My gas water heater is leaking", "water_heaters"),
        ("the kitchen sink is blocked", "drain_services"),
        ("dripping faucet", "general_plumbing"),
        ("hello", ""),
    ],
)
def test_service_from_text(text: str, service: str) -> None:
    assert find_service(text) == service


@pytest.mark.parametrize(
    ("text", "window"),
    [
        ("after 4", ("16:00", "20:00")),
        ("between 9 and 11 am", ("09:00", "11:00")),
        ("from 2 to 5 pm", ("14:00", "17:00")),
        ("in the morning", ("08:00", "12:00")),
        ("soon", ("", "")),
    ],
)
def test_window_from_text(text: str, window: tuple[str, str]) -> None:
    assert find_window(text) == window


def test_day_from_text() -> None:
    today = NOW.astimezone(TORONTO_TZ).date()
    assert str(find_day("tomorrow", today)) == "2026-12-22"
    assert str(find_day("on Monday", today)) == "2026-12-28"
    assert find_day("2026-13-40", today) is None
