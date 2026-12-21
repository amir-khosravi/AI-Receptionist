"""A scripted receptionist for the local demo. It is not an AI: keywords and patterns fill in a form.

It implements the chat API's ``Agent`` interface and calls the same workflow methods the real
agent reaches as MCP tools, in the order ``agent/instructions.md`` prescribes.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import date, timedelta

from chat_api.agent import AgentTurn, StreamEvent, TextDelta, TurnCompleted
from receptionist import models as m
from receptionist.seed import SKILLS
from receptionist.util import new_id, normalize_phone, postal_fsa

from .world import World

SAMPLE_DETAILS = "Sam Tester, 416-555-0177, 25 Test Road, Scarborough, M1B 2K3"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MAX_CONVERSATIONS = 200

_PHONE = re.compile(r"\+?1?[\s.-]*\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4}")
_REFERENCE = re.compile(r"\bNX-[A-Z0-9]{8,16}\b", re.IGNORECASE)
_ADDRESS = re.compile(r"\b\d{1,5}\s+(?!am\b|pm\b)[a-z][a-z .'-]+(?:,\s*[a-z][a-z .'-]+)?", re.IGNORECASE)
_NAME = re.compile(r"(?:my name is|this is|i am|i'm)\s+([a-z][a-z'-]+(?:\s+[a-z][a-z'-]+)?)", re.IGNORECASE)
_LEADING_NAME = re.compile(r"^\s*([a-z][a-z'-]+(?:\s+[a-z][a-z'-]+){0,2})\s*,", re.IGNORECASE)
_CLOCK = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
_BETWEEN = re.compile(rf"(?:between|from)\s+{_CLOCK}\s*(?:and|to|-)\s*{_CLOCK}", re.IGNORECASE)
_AFTER = re.compile(rf"after\s+{_CLOCK}", re.IGNORECASE)
_YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|confirm|book it|works|please do)\b", re.IGNORECASE)
_NO = re.compile(r"\b(no|nope|not|none|don't|neither|nothing)\b", re.IGNORECASE)
_GAS = re.compile(r"\b(smell\w*|hiss\w*)\b.*\bgas\b|\bgas\b.*\b(smell\w*|hiss\w*|leak)\b", re.IGNORECASE)
_EMERGENCY = re.compile(r"\b(burst|flood\w*|spark\w*|water near (the )?(outlet|panel)\w*)\b", re.IGNORECASE)

SAFETY_QUESTION = (
    "First, a quick safety check. Is there any smell of gas, active flooding, or water near electrical outlets?"
)
GAS_REPLY = (
    "Please leave the building now. Don't use switches or phones inside. From outside, call your gas utility's "
    "emergency line or 911. Tell me when you are safe and I'll carry on."
)
EMERGENCY_REPLY = (
    "I'm treating this as an emergency. If you can reach it safely, shut the main water valve, and keep away "
    "from any wet outlets."
)


@dataclass(frozen=True)
class Conversation:
    """What has been said so far. Immutable, so a failed turn leaves the earlier one intact."""

    service: str = ""
    issue: str = ""
    emergency: bool = False
    safety_asked: bool = False
    safe: bool = False
    gas: bool = False
    name: str = ""
    phone: str = ""
    address: str = ""
    postal: str = ""
    day: date | None = None
    time_from: str = ""
    time_to: str = ""
    consent: bool | None = None
    consent_asked: bool = False
    reference: str = ""
    cancelling: bool = False
    rescheduling: bool = False


def find_service(text: str) -> str:
    """The skill whose longest keyword appears in the text ("water heater" beats "leak")."""
    lowered = text.lower()
    matches = [
        (len(keyword), str(skill["skill_code"]))
        for skill in SKILLS
        for keyword in skill["keywords"]
        if keyword in lowered
    ]
    return max(matches)[1] if matches else ""


def _hour(hour: str, minute: str | None, half: str | None) -> str:
    value = int(hour) % 24
    if ((half or "").lower() == "pm" and value < 12) or (not half and value < 8):
        value += 12
    return f"{value:02d}:{int(minute or 0):02d}"


def find_window(text: str) -> tuple[str, str]:
    lowered = text.lower()
    if between := _BETWEEN.search(text):
        h1, m1, half1, h2, m2, half2 = between.groups()
        return _hour(h1, m1, half1 or half2), _hour(h2, m2, half2)
    if after := _AFTER.search(text):
        return _hour(*after.groups()), "20:00"
    for word, window in (
        ("morning", ("08:00", "12:00")),
        ("afternoon", ("12:00", "17:00")),
        ("evening", ("16:00", "20:00")),
        ("any time", ("08:00", "20:00")),
        ("anytime", ("08:00", "20:00")),
    ):
        if word in lowered:
            return window
    return "", ""


def find_day(text: str, today: date) -> date | None:
    lowered = text.lower()
    if iso := re.search(r"\b\d{4}-\d{2}-\d{2}\b", text):
        try:
            return date.fromisoformat(iso.group())
        except ValueError:
            return None
    if "tomorrow" in lowered:
        return today + timedelta(days=1)
    if "today" in lowered:
        return today
    for index, name in enumerate(WEEKDAYS):
        if name in lowered:
            return today + timedelta(days=(index - today.weekday()) % 7 or 7)
    return None


class ScriptedReceptionist:
    """Agent interface for ``chat_api.app.Services``."""

    def __init__(self, world: World, delay_seconds: float = 0.0) -> None:
        self._world = world
        self._delay = delay_seconds
        self._conversations: dict[str, Conversation] = {}

    async def reply(self, text: str, previous_response_id: str | None) -> AgentTurn:
        message = text.split("\n\n", 1)[-1]  # the chat API puts the date line first
        before = self._conversations.get(previous_response_id or "", Conversation())
        answer, after, suggestions = self._answer(message, before)
        response_id = new_id("scripted")
        self._conversations[response_id] = after
        while len(self._conversations) > MAX_CONVERSATIONS:
            self._conversations.pop(next(iter(self._conversations)))
        self._world.suggestions = suggestions
        return AgentTurn(text=answer, response_id=response_id)

    async def stream(self, text: str, previous_response_id: str | None) -> AsyncIterator[StreamEvent]:
        turn = await self.reply(text, previous_response_id)
        for piece in re.findall(r"\S+\s*", turn.text):
            if self._delay:
                await asyncio.sleep(self._delay)
            yield TextDelta(piece)
        yield TurnCompleted(turn.response_id)

    async def aclose(self) -> None:
        return None

    # -- one turn -----------------------------------------------------------------
    def _answer(self, text: str, talk: Conversation) -> tuple[str, Conversation, list[str]]:
        reference = _REFERENCE.search(text)
        if reference:
            digits = _PHONE.search(text) or re.search(r"\b\d{4}\b", _REFERENCE.sub("", text))
            phone = digits.group().strip() if digits else (talk.phone if talk.reference == reference.group() else "")
            if not phone:
                return "What are the last 4 digits of the phone number on that request?", talk, []
            talk = replace(talk, reference=reference.group().upper(), phone=phone)
            return self._status(talk)
        if talk.reference:
            return self._after_request(text, talk)
        return self._intake(text, talk)

    def _intake(self, text: str, talk: Conversation) -> tuple[str, Conversation, list[str]]:
        opening = ""
        if talk.gas:
            if not re.search(r"\b(safe|outside|out)\b", text, re.IGNORECASE):
                return GAS_REPLY, talk, ["I'm outside and safe"]
            talk = replace(talk, gas=False, safe=True)
            opening = "Good, thank you. "
        elif _GAS.search(text) and not _NO.search(text):
            talk = replace(talk, gas=True, issue=talk.issue or text)
            return GAS_REPLY, replace(talk, service=talk.service or find_service(text)), ["I'm outside and safe"]
        elif _EMERGENCY.search(text) and not _NO.search(text):
            talk = replace(talk, emergency=True, safe=True)
            opening = EMERGENCY_REPLY + "\n\n"
        elif talk.safety_asked and not talk.safe:
            if not _NO.search(text):
                return (
                    "Which one is it: gas, flooding, or water near outlets?",
                    talk,
                    [
                        "None of those",
                        "It is flooding",
                        "I smell gas",
                    ],
                )
            talk = replace(talk, safe=True)
            opening = "Good. "

        talk = self._fill(text, talk)
        if not talk.service:
            return (
                opening + "What needs fixing? I can help with general plumbing, drains and water heaters.",
                talk,
                ["My water heater is dripping", "My kitchen drain is blocked", "A pipe has burst"],
            )
        if not talk.safe:
            return SAFETY_QUESTION, replace(talk, safety_asked=True), ["None of those", "It is flooding", "I smell gas"]
        missing = [
            label
            for label, value in (
                ("name", talk.name),
                ("phone number", talk.phone),
                ("street address", talk.address),
                ("postal code", talk.postal),
            )
            if not value
        ]
        if missing:
            wanted = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
            return f"{opening}I need your {wanted}.", talk, [SAMPLE_DETAILS]
        if talk.day is None or not talk.time_from:
            return opening + "Which day suits you, and what time?", talk, self._time_suggestions()
        if talk.consent is None:
            return (
                opening + "May we text you when a technician offers a time?",
                replace(talk, consent_asked=True),
                ["Yes, text me", "No texts, please"],
            )
        return self._submit(talk, opening)

    def _fill(self, text: str, talk: Conversation) -> Conversation:
        """Take every detail the message contains, so a long first message is not asked about again."""
        phone = _PHONE.search(text)
        rest = _PHONE.sub("", text)
        address = _ADDRESS.search(rest)
        name = _NAME.search(text) or (_LEADING_NAME.match(text) if phone or address else None)
        time_from, time_to = find_window(text)
        service = talk.service or find_service(text)
        consent = talk.consent
        if talk.consent_asked and consent is None:
            consent = False if _NO.search(text) else True if _YES.search(text) else None
        return replace(
            talk,
            service=service,
            issue=talk.issue or (text if service else ""),
            phone=talk.phone or ((normalize_phone(phone.group()) or "") if phone else ""),
            address=talk.address or (address.group().strip() if address else ""),
            postal=talk.postal or postal_fsa(text) or "",
            name=talk.name or (name.group(1).title() if name else ""),
            day=find_day(text, self._world.today()) or talk.day,
            time_from=time_from or talk.time_from,
            time_to=time_to or talk.time_to,
            consent=consent,
        )

    def _time_suggestions(self) -> list[str]:
        day = self._world.today() + timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        name = "Tomorrow" if day == self._world.today() + timedelta(days=1) else WEEKDAYS[day.weekday()].title()
        return [f"{name} after 4 PM", f"{name} morning", f"{name} any time"]

    # -- tools ----------------------------------------------------------------------
    def _submit(self, talk: Conversation, opening: str) -> tuple[str, Conversation, list[str]]:
        assert talk.day is not None
        created = self._world.call_tool(
            "create_service_request",
            customer_name=talk.name,
            callback_phone=talk.phone,
            address=talk.address,
            postal_code=talk.postal,
            service_type=talk.service,
            issue=talk.issue,
            preferred_date=talk.day.isoformat(),
            preferred_time_from=talk.time_from,
            preferred_time_to=talk.time_to,
            sms_consent=bool(talk.consent),
            is_emergency=talk.emergency,
        )
        if "error" in created:
            return (
                f"{created['message']} Which day and time suit you?",
                replace(talk, day=None, time_from="", time_to=""),
                self._time_suggestions(),
            )
        reference = created["tracking_reference"]
        talk = replace(talk, reference=reference)
        found = self._world.call_tool(
            "find_matching_technicians", tracking_token=reference, phone=talk.phone, correlation_id=new_id("demo")
        )
        if not found.get("candidates"):
            return (
                f"Nobody is available for that time. Your request is saved as {reference}. "
                "Would another day or time work?",
                replace(talk, rescheduling=True),
                self._time_suggestions(),
            )
        sent = self._world.call_tool("send_technician_request", tracking_token=reference, phone=talk.phone)
        if sent.get("status") != m.AWAITING_TECHNICIAN:
            return self._status(talk)
        who = f"{sent['technician']} is" if sent.get("technician") else "Two on-call technicians are"
        return (
            f"{opening}Your request is in. {who} being asked by text now, so nothing is booked yet.\n\n"
            f"Your tracking reference is {reference}. Keep it with your phone number to check on the request.",
            talk,
            ["Any update?"],
        )

    def _status(self, talk: Conversation) -> tuple[str, Conversation, list[str]]:
        view = self._world.call_tool("get_service_request_status", tracking_token=talk.reference, phone=talk.phone)
        if "error" in view:
            return "I couldn't find a request with that reference and phone number.", replace(talk, reference=""), []
        status = view["status"]
        if status == m.AWAITING_CUSTOMER_CONFIRMATION:
            return (
                f"{view['technician']} can come on {view['proposed_time']['spoken']}. Shall I book it?",
                talk,
                ["Yes, book it", "No, ask for another time"],
            )
        if status == m.CONFIRMED:
            return (
                f"You're booked: {view['technician']}, {view['proposed_time']['spoken']}.",
                talk,
                ["Move it to another time", "Cancel it"],
            )
        if status in m.TERMINAL_STATES:
            return f"That request is closed: {view['status_text']}.", talk, ["Start a new request"]
        return f"Your request is {view['status_text']}.", talk, ["Any update?", "Cancel it"]

    def _after_request(self, text: str, talk: Conversation) -> tuple[str, Conversation, list[str]]:
        lowered = text.lower()
        key = {"tracking_token": talk.reference, "phone": talk.phone}
        if "new request" in lowered:
            return self._intake("", Conversation())
        if talk.cancelling:
            talk = replace(talk, cancelling=False)
            if _NO.search(text) or not _YES.search(text):
                return "Fine, nothing has changed.", talk, ["Any update?"]
            view = self._world.call_tool("cancel_booking", **key)
            if not view.get("cancelled"):
                return self._status(talk)
            return "It's cancelled, and the technician has been told.", talk, ["Start a new request"]
        if "cancel" in lowered:
            return (
                "Do you want me to cancel this request?",
                replace(talk, cancelling=True),
                ["Yes, cancel", "No, keep it"],
            )
        if talk.rescheduling or re.search(r"\b(move|reschedule)\b", lowered):
            return self._reschedule(text, replace(talk, rescheduling=True))

        current = self._world.call_tool("get_service_request_status", **key)
        if current.get("status") == m.AWAITING_CUSTOMER_CONFIRMATION and (_YES.search(text) or _NO.search(text)):
            accepts = not _NO.search(text)
            view = self._world.call_tool(
                "confirm_booking", **key, customer_accepts=accepts, correlation_id=new_id("demo")
            )
            if view.get("confirmed"):
                return (
                    f"Done. {view['technician']} will come on {view['proposed_time']['spoken']}, "
                    "and it is in the calendar.",
                    talk,
                    ["Move it to another time", "Cancel it"],
                )
            if accepts:
                return f"It is not booked yet. {view.get('message', '')}".strip(), talk, ["Any update?"]
            return "I've released that time and asked the technician for another one.", talk, ["Any update?"]
        return self._status(talk)

    def _reschedule(self, text: str, talk: Conversation) -> tuple[str, Conversation, list[str]]:
        day = find_day(text, self._world.today())
        time_from, time_to = find_window(text)
        if day is None or not time_from:
            return "Which day and time would suit you better?", talk, self._time_suggestions()
        view = self._world.call_tool(
            "reschedule_booking",
            tracking_token=talk.reference,
            phone=talk.phone,
            preferred_date=day.isoformat(),
            preferred_time_from=time_from,
            preferred_time_to=time_to,
            correlation_id=new_id("demo"),
        )
        if view.get("error") == "no_availability":
            return "Nobody is available then, so nothing has changed. Another time?", talk, self._time_suggestions()
        if "error" in view:
            return str(view["message"]), replace(talk, rescheduling=False), ["Any update?"]
        return (
            "I've asked a technician by text for the new time. Any earlier booking has been released.",
            replace(talk, rescheduling=False),
            ["Any update?"],
        )
