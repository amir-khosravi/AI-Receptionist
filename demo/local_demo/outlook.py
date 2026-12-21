"""An in-memory Outlook for the local demo: the calendar calls the booking workflow makes, and nothing else."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from receptionist.graph import GraphClient, GraphError, overlaps
from receptionist.seed import TECHNICIANS
from receptionist.util import TORONTO_TZ, TORONTO_TZ_NAME, new_id

# Sample appointments, repeated on every weekday so that whichever day is asked for looks like a working day.
SAMPLE_DAY: dict[str, list[tuple[str, time, time]]] = {
    "tech_john": [("Tap replacement", time(9), time(11)), ("Site visit", time(13), time(14, 30))],
    "tech_sara": [("Sewer camera", time(8), time(10)), ("Drain cleaning", time(12), time(13))],
    "tech_michael": [("Boiler service", time(10), time(12)), ("Tank inspection", time(14), time(16))],
}
SAMPLE_DAYS = 28


class InMemoryOutlook(GraphClient):
    """Honours ``transactionId`` as Graph does: repeating a create returns the first event."""

    def __init__(self, first_day: date) -> None:
        # GraphClient.__init__ sets up the Outlook token flow, which has no place here.
        self._events: dict[str, list[dict]] = {str(t["technician_id"]): [] for t in TECHNICIANS}
        for offset in range(SAMPLE_DAYS):
            day = first_day + timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            for calendar_id, appointments in SAMPLE_DAY.items():
                for subject, start, end in appointments:
                    self._add(
                        calendar_id,
                        subject,
                        datetime.combine(day, start, tzinfo=TORONTO_TZ),
                        datetime.combine(day, end, tzinfo=TORONTO_TZ),
                    )

    def _add(self, calendar_id: str, subject: str, start: datetime, end: datetime, **fields: object) -> dict:
        def local(value: datetime) -> dict[str, str]:
            return {
                "dateTime": value.astimezone(TORONTO_TZ).replace(tzinfo=None).isoformat(),
                "timeZone": TORONTO_TZ_NAME,
            }

        event = {
            "id": new_id("evt"),
            "subject": subject,
            "start": local(start),
            "end": local(end),
            "isAllDay": False,
            "showAs": "busy",
            "createdDateTime": datetime.now(TORONTO_TZ).isoformat(),
            **fields,
        }
        self._events[calendar_id].append(event)
        return dict(event)

    def calendar_map(self, correlation_id: str) -> dict[str, str]:
        return {str(t["calendar_name"]): str(t["technician_id"]) for t in TECHNICIANS}

    def calendar_view(self, calendar_id: str, start: datetime, end: datetime, correlation_id: str) -> list[dict]:
        return [dict(e) for e in self._events[calendar_id] if overlaps(e, start, end)]

    def create_event(
        self,
        calendar_id: str,
        subject: str,
        body_text: str,
        start: datetime,
        end: datetime,
        correlation_id: str,
        location: str | None = None,
        show_as: str = "busy",
        transaction_id: str | None = None,
    ) -> dict:
        for event in self._events[calendar_id]:
            if transaction_id and event.get("transactionId") == transaction_id:
                return dict(event)
        return self._add(calendar_id, subject, start, end, showAs=show_as, transactionId=transaction_id)

    def update_event(self, event_id: str, changes: dict, correlation_id: str) -> dict:
        for events in self._events.values():
            for event in events:
                if event["id"] == event_id:
                    event.update(changes)
                    return dict(event)
        raise GraphError(404, "ErrorItemNotFound", "The event does not exist.")

    def delete_event(self, event_id: str, correlation_id: str) -> None:
        for calendar_id, events in self._events.items():
            self._events[calendar_id] = [e for e in events if e["id"] != event_id]
