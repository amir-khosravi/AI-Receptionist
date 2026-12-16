"""Shared fakes and helpers for the workflow tests: in-memory Outlook, a settable clock,
and shortcuts that drive a request to a given state."""

import os
from datetime import UTC, datetime

os.environ.setdefault("GRAPH_CLIENT_ID", "00000000-0000-0000-0000-000000000000")
os.environ["SMS_WEBHOOK_SECRET"] = "test-secret"

from receptionist.graph import GraphError
from receptionist.sms import InboundSms
from receptionist.util import TORONTO_TZ, normalize_phone
from receptionist.workflow import CALENDAR_QUEUE, OUTBOUND_QUEUE

# Wednesday 2026-09-16 (a normal weekday for every seeded schedule)
DAY = "2026-09-16"
NOW = datetime(2026, 9, 16, 12, 0, tzinfo=TORONTO_TZ).astimezone(UTC)
CAL = {"John - Plumbing": "cal_john", "Sara - Drain Services": "cal_sara", "Michael - Water Heaters": "cal_michael"}


def ev(subject, start, end, all_day=False):
    return {
        "subject": subject,
        "isAllDay": all_day,
        "start": {"dateTime": start, "timeZone": "America/Toronto"},
        "end": {"dateTime": end, "timeZone": "America/Toronto"},
    }


class FakeGraph:
    """In-memory Outlook. Honours transactionId the way Graph does (a repeated create returns
    the first event) and stamps createdDateTime so conflict tie-breaks can be tested."""

    def __init__(self):
        self.events = {cid: [] for cid in CAL.values()}
        self.created = []
        self.deleted = []
        self.updated = []
        self.fail_create = None
        self.fail_update = None
        self.fail_all = None
        self.on_create = None  # hook: runs inside create, before it returns (to stage races)
        self.pause = None  # (entered, release) events: the next event write blocks until released
        self._seq = 0

    def _maybe_pause(self):
        if self.pause:
            (entered, release), self.pause = self.pause, None
            entered.set()
            assert release.wait(5), "test never released the paused Graph call"

    def calendar_map(self, correlation_id):
        if self.fail_all:
            raise self.fail_all
        return dict(CAL)

    def calendar_view(self, calendar_id, start, end, correlation_id):
        from receptionist.graph import overlaps

        return [dict(e) for e in self.events[calendar_id] if overlaps(e, start, end)]

    def add(self, calendar_id, subject, start, end, show_as="busy", created=None, txn=None):
        self._seq += 1
        event = ev(subject, start, end) | {
            "id": f"evt_{self._seq}",
            "showAs": show_as,
            "createdDateTime": created or f"2026-09-16T10:00:{self._seq:02d}Z",
            "transactionId": txn,
            "calendar": calendar_id,
        }
        self.events[calendar_id].append(event)
        return event

    def create_event(
        self, calendar_id, subject, body, start, end, correlation_id, location=None, show_as="busy", transaction_id=None
    ):
        if self.fail_create:
            raise self.fail_create
        self._maybe_pause()
        for events in self.events.values():
            for existing in events:
                if transaction_id and existing.get("transactionId") == transaction_id:
                    return dict(existing)
        event = self.add(
            calendar_id,
            subject,
            start.replace(tzinfo=None).isoformat(),
            end.replace(tzinfo=None).isoformat(),
            show_as=show_as,
            txn=transaction_id,
        )
        self.created.append(event)
        if self.on_create:
            hook, self.on_create = self.on_create, None
            hook(event)
        return dict(event)

    def update_event(self, event_id, changes, correlation_id):
        if self.fail_update:
            raise self.fail_update
        self._maybe_pause()
        for events in self.events.values():
            for existing in events:
                if existing["id"] == event_id:
                    existing.update(changes)
                    self.updated.append(event_id)
                    return dict(existing)
        raise GraphError(404, "ErrorItemNotFound", "gone")

    def delete_event(self, event_id, correlation_id):
        self.deleted.append(event_id)
        for cid in self.events:
            self.events[cid] = [e for e in self.events[cid] if e["id"] != event_id]

    def booked(self, calendar_id="cal_michael"):
        """Events that hold the technician's time (busy or tentative), excluding status markers."""
        return [e for e in self.events[calendar_id] if e.get("showAs") in ("busy", "tentative")]


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def create(wf, **overrides):
    args = dict(
        customer_name="Ali Test",
        callback_phone="416-555-0199",
        address="10 Test St, Scarborough",
        postal_code="M1B 2K3",
        service_type="water_heaters",
        issue="gas water heater leaking",
        preferred_date=DAY,
        preferred_time_from="16:00",
        preferred_time_to="20:00",
        sms_consent=True,
        is_emergency=False,
    )
    args.update(overrides)
    return wf.create_service_request(**args)


def drain_outbound(wf):
    """Process every queued message like the queue triggers would."""
    results = []
    while wf.queue.sent:
        queue_name, payload = wf.queue.sent.pop(0)
        if queue_name == OUTBOUND_QUEUE:
            results.append(wf.process_outbound(payload))
        else:
            assert queue_name == CALENDAR_QUEUE
            wf.process_calendar_op(payload)
    return results


def reply(wf, from_phone, body, message_id=None):
    return wf.handle_inbound(
        InboundSms(
            "mock",
            message_id or f"msg_{body}_{from_phone}",
            normalize_phone(from_phone),
            None,
            body,
            "2026-09-16T17:00:00Z",
        )
    )


def sent_to(wf, phone):
    return [s["body"] for s in wf.sms.sent if s["to"] == phone]


MICHAEL, JOHN, SARA, CUSTOMER = "+15555550103", "+15555550101", "+15555550102", "+14165550199"


def to_proposed(wf, body="5:30 PM", **overrides):
    """A request whose technician (Michael) proposed a time, presented to the customer."""
    token, phone, _ = to_awaiting(wf, **overrides)
    reply(wf, MICHAEL, body)
    wf.get_service_request_status(token, phone)
    return token, phone


def status_of(wf, token, phone="4165550199"):
    return wf._request_by_token(token, phone)


def to_awaiting(wf, **overrides):
    created = create(wf, **overrides)
    token, phone = created["tracking_reference"], "4165550199"
    wf.find_matching_technicians(token, phone, "c")
    sent = wf.send_technician_request(token, phone)
    drain_outbound(wf)
    return token, phone, sent
