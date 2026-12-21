"""One local copy of the whole system: the real booking workflow with everything outside it replaced.

Real: ``receptionist.workflow`` (matching, state machine, holds, confirmation), the reply parser, the text
templates and the signed-webhook check. Replaced: Table Storage (``MemoryStore``), Outlook
(``InMemoryOutlook``), the SMS carrier (recorded, never sent) and the queue triggers (``pump``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from receptionist import models as m
from receptionist.graph import STATUS_PATTERN, local_day_window, parse_graph_datetime
from receptionist.matching import schedule_windows
from receptionist.sms import InboundSms, MockSmsProvider
from receptionist.store import MemoryStore
from receptionist.util import TORONTO_TZ, new_id
from receptionist.workflow import CALENDAR_QUEUE, OUTBOUND_QUEUE, Queue, Workflow

from .outlook import InMemoryOutlook

WEBHOOK_SECRET = "local-demo"  # signs simulated replies; protects nothing, the demo only listens locally
MAX_SKIP_MINUTES = 24 * 60


class World:
    """State of the demo. One visitor at a time: it runs on the visitor's own computer."""

    def __init__(self, real_clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._real_clock = real_clock
        self.reset()

    def reset(self) -> None:
        self._skipped = timedelta()
        self.sms = MockSmsProvider(webhook_secret=WEBHOOK_SECRET)
        self.queue = Queue()
        self.outlook = InMemoryOutlook(self.today())
        self.store = MemoryStore()
        self.workflow = Workflow(self.store, self.outlook, self.sms, self.queue, clock=self.now)
        self.suggestions: list[str] = []
        self._texts: list[dict[str, str]] = []
        self._activity: list[dict[str, str]] = []
        self._seen_events: set[str] = set()
        self._recorded = 0

    # -- clock ------------------------------------------------------------------
    def now(self) -> datetime:
        return self._real_clock() + self._skipped

    def today(self) -> date:
        return self.now().astimezone(TORONTO_TZ).date()

    def skip(self, minutes: int) -> None:
        """Move the demo clock forward, then do what the every-minute expiry timer does."""
        self._skipped += timedelta(minutes=min(max(minutes, 1), MAX_SKIP_MINUTES))
        self._note("clock", f"Clock moved forward {minutes} minutes")
        self.workflow.expire_requests()
        self.pump()

    # -- what the Functions triggers do in Azure --------------------------------
    def pump(self) -> None:
        """Handle every queued message, as the queue triggers in ``function_app.py`` do."""
        while self.queue.sent:
            name, payload = self.queue.sent.pop(0)
            if name == OUTBOUND_QUEUE:
                self.workflow.process_outbound(payload)
            elif name == CALENDAR_QUEUE:
                self.workflow.process_calendar_op(payload)
        self._collect()

    def call_tool(self, name: str, **arguments: Any) -> dict:
        """Call one of the agent's MCP tools. Errors come back as data, as they do for the real agent."""
        try:
            result: dict = getattr(self.workflow, name)(**arguments)
            outcome = str(result.get("status") or "ok")
        except m.WorkflowError as exc:
            result, outcome = {"error": exc.code, "message": str(exc)}, exc.code
        self._note("tool", name, outcome)
        self._collect()
        return result

    def technician_replies(self, technician_id: str, body: str) -> None:
        """A text from a technician's phone, through the same signature check as a carrier webhook."""
        technician = self.workflow.technician(technician_id)
        if technician is None:
            raise KeyError(technician_id)
        raw = json.dumps({"from": technician["phone"], "body": body, "message_id": new_id("sim")}).encode()
        signature = MockSmsProvider.sign(WEBHOOK_SECRET, raw)
        inbound: list[InboundSms] = self.sms.parse_inbound({"x-mock-signature": signature}, raw, "", {})
        self._add_text(technician_id, "in", body)
        for message in inbound:
            self.workflow.handle_inbound(message)
        self.pump()

    # -- what the page shows ----------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        self.workflow.expire_requests()
        self.pump()
        request = self._latest_request()
        day = date.fromisoformat(request["service_date"]) if request else self._next_working_day()
        return {
            "now": self.now().astimezone(TORONTO_TZ).isoformat(timespec="minutes"),
            "day": day.isoformat(),
            "request": self._request_view(request) if request else None,
            "technicians": [self._technician_view(t, day, request) for t in self.workflow.technicians()],
            "texts": self._texts,
            "activity": self._activity,
            "suggestions": self.suggestions,
        }

    def _next_working_day(self) -> date:
        day = self.today() + timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        return day

    def _latest_request(self) -> dict | None:
        rows = self.store.query("ServiceRequests", "PartitionKey eq 'request'")
        return max(rows, key=lambda r: (r["created_at"], r["etag"])) if rows else None

    def _request_view(self, request: dict) -> dict[str, Any]:
        return {
            "status": request["status"],
            "status_text": m.CUSTOMER_STATUS_TEXT[request["status"]],
            "job": request["reply_code"],
            "emergency": request["is_emergency"],
            "window_start": request["window_start"],
            "window_end": request["window_end"],
        }

    def _technician_view(self, technician: dict, day: date, request: dict | None) -> dict[str, Any]:
        technician_id = technician["technician_id"]
        start, end = local_day_window(day)
        ours = {request["hold_event_id"], request.get("graph_event_id")} if request else set()
        events = []
        for event in self.outlook.calendar_view(technician_id, start, end, "snapshot"):
            begins, finishes = parse_graph_datetime(event["start"]), parse_graph_datetime(event["end"])
            assert begins and finishes
            if STATUS_PATTERN.match(event["subject"]):
                continue
            kind = "busy"
            if event["id"] in ours or event["subject"].startswith("[NX"):
                kind = "hold" if event["showAs"] == "tentative" else "booked"
            events.append(
                {
                    "id": event["id"],
                    "subject": event["subject"],
                    "start": begins.isoformat(),
                    "end": finishes.isoformat(),
                    "kind": kind,
                }
            )
        offered = (request or {}).get("offered_technicians", "").split(",")
        awaiting = request is not None and request["status"] in m.OFFER_OPEN_STATES
        return {
            "id": technician_id,
            "name": technician["name"],
            "trade": m.SERVICE_TYPES[technician["skills"][0]],
            "shifts": [{"start": s.isoformat(), "end": e.isoformat()} for s, e in schedule_windows(technician, start)],
            "events": sorted(events, key=lambda e: e["start"]),
            "awaiting_reply": awaiting and technician_id in offered,
        }

    # -- recording --------------------------------------------------------------
    def _add_text(self, party: str, direction: str, body: str) -> None:
        self._texts.append(
            {"id": str(len(self._texts)), "party": party, "direction": direction, "body": body, "at": self._stamp()}
        )

    def _note(self, kind: str, label: str, outcome: str = "") -> None:
        self._activity.append(
            {
                "id": str(len(self._activity)),
                "kind": kind,
                "label": label,
                "outcome": outcome,
                "at": self._stamp(),
            }
        )

    def _stamp(self) -> str:
        return self.now().astimezone(TORONTO_TZ).isoformat(timespec="seconds")

    def _collect(self) -> None:
        """Pick up what the workflow did since the last call: status changes and recorded texts."""
        for event in self.store.query("RequestEvents", ""):
            if event["RowKey"] in self._seen_events:
                continue
            self._seen_events.add(event["RowKey"])
            if event["from_status"] != event["to_status"]:
                self._note("status", event["to_status"], event["kind"])
        phones = {t["phone"]: t["technician_id"] for t in self.workflow.technicians()}
        for message in self.sms.sent[self._recorded :]:
            party = phones.get(message["to"], "customer")
            self._add_text(party, "out", message["body"])
            self._note("text", party)
        self._recorded = len(self.sms.sent)
