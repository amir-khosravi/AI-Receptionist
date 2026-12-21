"""Service-request workflow: the business logic behind the MCP tools, the
queue handlers and the expiry timer. Everything here is unit-testable with
``MemoryStore``, a fake Graph client and ``MockSmsProvider``.

Public identifiers: customers only ever see the high-entropy tracking token
(``NX-...``); technicians only see a 4-character reply code. Internal request
ids never leave this module's return values.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta

from . import models as m
from . import notices
from .graph import (
    GraphClient,
    GraphError,
    OutlookAuthorizationError,
    blocking_overlaps,
    busy_in_window,
    day_status,
    first_free_slot,
)
from .matching import rank_candidates, scheduled_overlap
from .replies import default_duration, interpret_reply
from .seed import ensure_seeded
from .sms import DeliveryUpdate, InboundSms, SmsProvider
from .store import ConcurrencyConflict, Store, claim_idempotency, idempotency_seen, record_event
from .util import (
    TORONTO_TZ,
    iso_utc,
    mask_id,
    new_id,
    new_reply_code,
    new_tracking_token,
    normalize_phone,
    now_utc,
    parse_iso,
    phone_last4,
    postal_fsa,
    redact_phone,
    sha256,
    to_toronto,
    toronto_local,
)

logger = logging.getLogger("receptionist.workflow")

OUTBOUND_QUEUE = "sms-outbound"
INBOUND_QUEUE = "sms-inbound"
CALENDAR_QUEUE = "calendar-ops"  # retried calendar clean-up (delete a hold or a cancelled booking)


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


REPLY_TIMEOUT_MINUTES = _env_int("TECHNICIAN_REPLY_TIMEOUT_MINUTES", 30)
MAX_TECHNICIAN_ATTEMPTS = _env_int("MAX_TECHNICIAN_ATTEMPTS", 3)
BOOKING_HOLD_HOURS = _env_int("BOOKING_HOLD_HOURS", 12)  # customer must confirm within
# Emergencies: a short reply deadline, several technicians at once, a short hold, owner alerted.
EMERGENCY_REPLY_TIMEOUT_MINUTES = _env_int("EMERGENCY_REPLY_TIMEOUT_MINUTES", 5)
EMERGENCY_FANOUT = _env_int("EMERGENCY_FANOUT", 2)
EMERGENCY_HOLD_MINUTES = _env_int("EMERGENCY_HOLD_MINUTES", 60)
# The confirm step holds a lease this long; a crashed caller's lease is taken over after it.
ACCEPT_ATTEMPTS = 3  # tries to store a technician's offer while other messages change the request
CONFIRM_LEASE_SECONDS = _env_int("CONFIRM_LEASE_SECONDS", 120)
# How many "please reply YES, NO or a time" texts one request may send to a technician.
MAX_CLARIFICATIONS = _env_int("MAX_CLARIFICATIONS", 2)

# Deterministic Graph transactionIds: the same logical write always carries the same id.
_TXN_NAMESPACE = uuid.UUID("6f1c3a8e-2b7d-4f0e-9a51-0c8d7e2f4b19")


def transaction_id(*parts: str) -> str:
    return str(uuid.uuid5(_TXN_NAMESPACE, ":".join(parts)))


def _csv(value: str | None) -> list[str]:
    return [item for item in (value or "").split(",") if item]


class Queue:
    """Minimal queue abstraction (Azure Storage Queue or in-memory list)."""

    def __init__(self, sender=None):
        self._sender = sender
        self.sent: list[tuple[str, dict]] = []

    def send(self, queue_name: str, payload: dict) -> None:
        self.sent.append((queue_name, payload))
        if self._sender:
            self._sender(queue_name, json.dumps(payload))


def azure_queue_sender():
    from azure.identity import DefaultAzureCredential
    from azure.storage.queue import BinaryBase64EncodePolicy, QueueServiceClient

    uri = os.environ.get("AzureWebJobsStorage__queueServiceUri")
    if uri:
        credential = DefaultAzureCredential(
            managed_identity_client_id=os.environ.get("AzureWebJobsStorage__clientId"),
            exclude_interactive_browser_credential=True,
        )
        service = QueueServiceClient(uri, credential=credential)
    else:
        service = QueueServiceClient.from_connection_string(os.environ["AzureWebJobsStorage"])
    clients: dict = {}

    def send(queue_name: str, text: str) -> None:
        client = clients.get(queue_name)
        if client is None:
            client = service.get_queue_client(queue_name, message_encode_policy=BinaryBase64EncodePolicy())
            with contextlib.suppress(Exception):
                client.create_queue()
            clients[queue_name] = client
        client.send_message(text.encode("utf-8"))

    return send


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #


def _q(value: str) -> str:
    """Escape a value for an OData string literal."""
    return str(value).replace("'", "''")


def _require(value, code: str, message: str):
    if value in (None, "", []):
        raise m.WorkflowError(code, message)
    return value


def _parse_date(text: str) -> date:
    try:
        return datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise m.WorkflowError("invalid_date", "preferred_date must be YYYY-MM-DD (Toronto).") from exc


def _parse_hhmm(text: str | None, default: str) -> tuple[int, int]:
    raw = (text or default).strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if not match or not (0 <= int(match.group(1)) <= 23 and 0 <= int(match.group(2)) <= 59):
        raise m.WorkflowError("invalid_time", "Times must be HH:MM in 24-hour Toronto time.")
    return int(match.group(1)), int(match.group(2))


def _parse_window(preferred_date: str, time_from: str | None, time_to: str | None) -> tuple[datetime, datetime]:
    day = _parse_date(preferred_date)
    fh, fm = _parse_hhmm(time_from, "08:00")
    th, tm = _parse_hhmm(time_to, "20:00")
    window_start, window_end = toronto_local(day, fh, fm), toronto_local(day, th, tm)
    if window_end <= window_start:
        raise m.WorkflowError("invalid_window", "preferred_time_to must be after preferred_time_from.")
    return window_start, window_end


def _local_str(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = parse_iso(value)
        if value is None:
            return None
    return to_toronto(value).strftime("%Y-%m-%d %H:%M")


def _local_speech(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = parse_iso(value)
    return to_toronto(value).strftime("%A %B %d at %I:%M %p").replace(" 0", " ")


# --------------------------------------------------------------------------- #
# Workflow
# --------------------------------------------------------------------------- #


class Workflow:
    def __init__(self, store: Store, graph: GraphClient | None, sms: SmsProvider, queue: Queue, clock=None):
        self.store = store
        self.graph = graph
        self.sms = sms
        self.queue = queue
        self.clock = clock or now_utc
        ensure_seeded(store)

    # -- lookups --------------------------------------------------------------
    def technicians(self) -> list[dict]:
        return self.store.query("Technicians", "PartitionKey eq 'technician'")

    def technician(self, technician_id: str) -> dict | None:
        return self.store.get("Technicians", "technician", technician_id)

    def technicians_by_phone(self, phone: str) -> list[dict]:
        """Everyone reached on this number: a small business may share one phone."""
        return [tech for tech in self.technicians() if normalize_phone(tech.get("phone")) == phone]

    def _request(self, request_id: str) -> dict:
        entity = self.store.get("ServiceRequests", "request", request_id)
        if entity is None:
            raise m.WorkflowError("not_found", "No such request.", 404)
        return entity

    def _request_by_token(self, tracking_token: str, phone: str | None) -> dict:
        token = (tracking_token or "").strip().upper()
        if not re.fullmatch(r"NX-[A-Z0-9]{8,16}", token):
            raise m.WorkflowError("not_found", "No request matches that reference.", 404)
        rows = self.store.query(
            "ServiceRequests", f"PartitionKey eq 'request' and tracking_hash eq '{sha256(token)}'", limit=1
        )
        if not rows:
            raise m.WorkflowError("not_found", "No request matches that reference.", 404)
        entity = rows[0]
        # second factor: the callback phone (full number or last 4 digits)
        supplied = (phone or "").strip()
        if not supplied:
            raise m.WorkflowError(
                "verification_required", "Please provide the callback phone number used for the request.", 401
            )
        ok = normalize_phone(supplied) == entity.get("customer_phone") or (
            re.fullmatch(r"\d{4}", supplied) and supplied == phone_last4(entity.get("customer_phone"))
        )
        if not ok:
            logger.warning("REQUEST_LOOKUP_DENIED reference=%s", token[:6] + "…")
            raise m.WorkflowError("not_found", "No request matches that reference.", 404)
        return entity

    # -- state changes ----------------------------------------------------------
    def _transition(
        self,
        entity: dict,
        target: str,
        kind: str,
        detail: dict | None = None,
        actor: str = "system",
        etag: str | None = None,
        **fields,
    ) -> dict:
        """The only way a request changes status: checked against the state machine and
        written with the ETag of the version that was read (a stale writer gets ConcurrencyConflict)."""
        current = entity["status"]
        m.assert_transition(current, target)
        updated = dict(entity)
        updated.update(fields)
        updated["status"] = target
        updated["updated_at"] = iso_utc(self.clock())
        saved = self.store.update("ServiceRequests", updated, etag=etag or entity.get("etag"))
        record_event(self.store, entity["RowKey"], kind, current, target, detail, actor)
        logger.info("REQUEST_TRANSITION request=%s %s -> %s kind=%s", entity["RowKey"][-8:], current, target, kind)
        return saved

    def _touch(self, entity: dict, kind: str, detail: dict | None = None, actor: str = "system", **fields) -> dict:
        """Change fields without changing status (still ETag-checked and audited)."""
        updated = {**entity, **fields, "updated_at": iso_utc(self.clock())}
        saved = self.store.update("ServiceRequests", updated, etag=entity.get("etag"))
        record_event(self.store, entity["RowKey"], kind, entity["status"], entity["status"], detail, actor)
        return saved

    def fail_request(self, request_id: str, reason: str, detail: dict | None = None) -> bool:
        """Give up on a request (poison message, no technician left). Public so the Functions
        layer never calls ``_transition`` directly. False when the request can no longer fail."""
        entity = self.store.get("ServiceRequests", "request", request_id)
        if entity is None or not m.can_transition(entity["status"], m.FAILED):
            return False
        self._fail(entity, reason, detail or {})
        return True

    def _fail(self, entity: dict, reason: str, detail: dict, **fields) -> dict:
        failed = self._transition(
            entity, m.FAILED, reason, detail, "system", offered_technicians="", expires_at="", **fields
        )
        logger.warning("SERVICE_REQUEST_FAILED request=%s reason=%s", entity["RowKey"][-8:], reason)
        self._release_hold(entity, reason)
        self._notify_customer(failed, notices.customer_failed(), "failed")
        return failed

    def _window(self, entity: dict) -> tuple[datetime, datetime]:
        start, end = parse_iso(entity["window_start"]), parse_iso(entity["window_end"])
        assert start and end
        return start, end

    # -- outgoing SMS (always through the queue) -----------------------------------
    def _queue_sms(
        self,
        entity: dict,
        recipient: str,
        kind: str,
        to_phone: str | None,
        technician_id: str = "",
        body: str = "",
        send_now: bool = True,
    ) -> str:
        """Record an outbound SMS attempt and queue it. ``kind`` is ``dispatch`` (the job offer,
        rendered at send time and dropped if the offer is no longer open) or ``notice``."""
        attempt_id = new_id("sms")
        self.store.insert(
            "SmsMessages",
            {
                "PartitionKey": entity["RowKey"],
                "RowKey": attempt_id,
                "direction": "outbound",
                "kind": kind,
                "recipient": recipient,
                "technician_id": technician_id,
                "to_redacted": redact_phone(to_phone),
                "body": body,
                "status": "queued",
                "provider": "",
                "provider_message_id": "",
                "error": "",
                "created_at": iso_utc(self.clock()),
                "updated_at": iso_utc(self.clock()),
            },
        )
        if send_now:
            self.queue.send(OUTBOUND_QUEUE, {"request_id": entity["RowKey"], "attempt_id": attempt_id})
        return attempt_id

    def _notify_technician(self, entity: dict, technician_id: str, body: str) -> None:
        tech = self.technician(technician_id)
        if not tech or not tech.get("phone") or tech.get("sms_opt_out"):
            return
        self._queue_sms(entity, "technician", "notice", tech["phone"], technician_id=technician_id, body=body)

    def _notify_customer(self, entity: dict, body: str, reason: str) -> None:
        """Push, so the customer does not have to come back and ask. SMS only with consent."""
        if not entity.get("sms_consent"):
            record_event(
                self.store,
                entity["RowKey"],
                "customer_notice_skipped",
                entity["status"],
                entity["status"],
                {"reason": reason, "why": "no_sms_consent"},
            )
            return
        self._queue_sms(entity, "customer", "notice", entity.get("customer_phone"), body=body)
        record_event(
            self.store, entity["RowKey"], "customer_notified", entity["status"], entity["status"], {"reason": reason}
        )

    def _notify_owner(self, entity: dict, body: str) -> None:
        owner = normalize_phone(os.environ.get("OWNER_ALERT_PHONE"))
        if owner:
            self._queue_sms(entity, "owner", "notice", owner, body=body)

    # -- calendar helpers -------------------------------------------------------------
    def _calendar_id(self, tech: dict, correlation_id: str, cache: dict | None = None) -> str | None:
        if self.graph is None:
            return None
        cache = cache if cache is not None else {}
        if "calendars" not in cache:
            cache["calendars"] = self.graph.calendar_map(correlation_id)
        return cache["calendars"].get(tech.get("calendar_name"))

    def _ensure_event(
        self,
        calendar_id: str,
        subject: str,
        body: str,
        start: datetime,
        end: datetime,
        txn: str,
        correlation_id: str,
        location: str | None = None,
        show_as: str = "busy",
    ) -> dict:
        """Create an event at most once per ``txn``. Graph recognises a repeated transactionId;
        if it answers with a conflict instead, the event already exists and we look it up."""
        assert self.graph is not None
        try:
            return self.graph.create_event(
                calendar_id,
                subject,
                body,
                start,
                end,
                correlation_id,
                location=location,
                show_as=show_as,
                transaction_id=txn,
            )
        except GraphError as exc:
            if exc.status_code not in (409, 0):
                raise
            existing = [
                e
                for e in self.graph.calendar_view(calendar_id, start, end, correlation_id)
                if e.get("transactionId") == txn
            ]
            if existing:
                return existing[0]
            raise

    def _queue_event_delete(self, entity: dict, event_id: str, reason: str) -> None:
        """Calendar clean-up is retried through a queue: a cancellation must not fail
        because Outlook was slow, and a leftover hold must not stay on the calendar."""
        if not event_id:
            return
        self.queue.send(CALENDAR_QUEUE, {"op": "delete_event", "request_id": entity["RowKey"], "event_id": event_id})
        record_event(
            self.store,
            entity["RowKey"],
            "calendar_delete_queued",
            entity["status"],
            entity["status"],
            {"reason": reason, "event": mask_id(event_id)},
        )

    def _release_hold(self, entity: dict, reason: str) -> None:
        self._queue_event_delete(entity, entity.get("hold_event_id") or "", reason)

    def process_calendar_op(self, message: dict) -> dict:
        """Queue handler for calendar clean-up. Raising lets the queue retry; 404 counts as done."""
        if message.get("op") != "delete_event":
            raise m.WorkflowError("unknown_op", "Unknown calendar operation.", 400)
        if self.graph is None:
            raise m.WorkflowError("graph_unavailable", "Calendar service is not configured.", 503)
        self.graph.delete_event(message["event_id"], new_id("cal"))
        logger.info("CALENDAR_EVENT_DELETED request=%s", str(message.get("request_id", ""))[-8:])
        return {"deleted": True}

    # -- 1. create --------------------------------------------------------------
    def create_service_request(
        self,
        *,
        customer_name: str,
        callback_phone: str,
        address: str,
        postal_code: str | None,
        service_type: str,
        issue: str,
        preferred_date: str,
        preferred_time_from: str | None = None,
        preferred_time_to: str | None = None,
        sms_consent: bool = False,
        is_emergency: bool = False,
        idempotency_key: str | None = None,
    ) -> dict:
        _require(customer_name, "missing_name", "Customer name is required.")
        phone = normalize_phone(callback_phone)
        if not phone:
            raise m.WorkflowError(
                "invalid_phone", "A valid callback phone number is required (international numbers start with +)."
            )
        _require(address, "missing_address", "Service address is required.")
        if service_type not in m.SERVICE_TYPES:
            raise m.WorkflowError("invalid_service_type", f"service_type must be one of {sorted(m.SERVICE_TYPES)}.")
        _require(issue, "missing_issue", "A short issue description is required.")
        window_start, window_end = _parse_window(preferred_date, preferred_time_from, preferred_time_to)
        if window_end < self.clock():
            raise m.WorkflowError("window_in_past", "The requested time window is already in the past.")
        fsa = postal_fsa(postal_code) or postal_fsa(address)

        if idempotency_key and not claim_idempotency(self.store, idempotency_key, "create_service_request"):
            rows = self.store.query(
                "ServiceRequests", f"PartitionKey eq 'request' and idempotency_key eq '{_q(idempotency_key)}'", limit=1
            )
            if rows:
                return self.public_view(rows[0], include_token=False) | {"duplicate": True}

        request_id = new_id("req")
        token = new_tracking_token()
        entity = {
            "PartitionKey": "request",
            "RowKey": request_id,
            "status": m.NEW,
            "tracking_hash": sha256(token),
            "reply_code": new_reply_code(),
            "idempotency_key": idempotency_key or "",
            "customer_name": customer_name.strip()[:80],
            "customer_phone": phone,
            "address": address.strip()[:200],
            "postal_fsa": fsa or "",
            "service_type": service_type,
            "issue": issue.strip()[:500],
            "is_emergency": bool(is_emergency),
            "sms_consent": bool(sms_consent),
            "service_date": window_start.date().isoformat(),
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "candidates": [],
            "tried_technicians": "",
            "skipped_technicians": "",
            "offered_technicians": "",
            "assigned_technician_id": "",
            "clarifications_sent": 0,
            "proposed_start": "",
            "proposed_end": "",
            "hold_event_id": "",
            "expires_at": "",
            "lease_id": "",
            "lease_until": "",
            "created_at": iso_utc(self.clock()),
            "updated_at": iso_utc(self.clock()),
        }
        saved = self.store.insert("ServiceRequests", entity)
        record_event(
            self.store, request_id, "created", None, m.NEW, {"service_type": service_type, "fsa": fsa or ""}, "agent"
        )
        logger.info(
            "SERVICE_REQUEST_CREATED request=%s service=%s fsa=%s emergency=%s",
            request_id[-8:],
            service_type,
            fsa or "?",
            bool(is_emergency),
        )
        view = self.public_view(saved, include_token=False)
        view["tracking_reference"] = token
        return view

    # -- 2. match -----------------------------------------------------------------
    def _outlook_status_for(self, technician: dict, day: date, correlation_id: str, cache: dict) -> str:
        if self.graph is None:
            return "WORKING"
        calendar_id = self._calendar_id(technician, correlation_id, cache)
        if not calendar_id:
            return "CALENDAR_NOT_FOUND"
        key = f"{calendar_id}:{day}"
        if key not in cache:
            status, _, events = day_status(self.graph, calendar_id, day, correlation_id)
            cache[key] = (status, events)
        return cache[key][0]

    def _pending_load(self, technician_id: str) -> int:
        rows = self.store.query("ServiceRequests", f"PartitionKey eq 'request' and status eq '{m.AWAITING_TECHNICIAN}'")
        return sum(1 for r in rows if technician_id in _csv(r.get("offered_technicians")))

    def _rank(
        self, entity: dict, window_start: datetime, window_end: datetime, correlation_id: str, exclude: set[str]
    ) -> tuple[list[dict], list[dict]]:
        cache: dict = {}
        day = window_start.date()
        return rank_candidates(
            self.technicians(),
            entity["service_type"],
            entity.get("postal_fsa") or entity.get("address"),
            window_start,
            window_end,
            outlook_status=lambda t: self._outlook_status_for(t, day, correlation_id, cache),
            pending_load=self._pending_load,
            emergency=bool(entity.get("is_emergency")),
            exclude_ids=exclude,
        )

    def find_matching_technicians(self, tracking_token: str, phone: str, correlation_id: str) -> dict:
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] not in (m.NEW, m.MATCHING, m.TECHNICIAN_DECLINED, m.TECHNICIAN_TIMED_OUT):
            raise m.WorkflowError("invalid_state", f"Request is {m.CUSTOMER_STATUS_TEXT.get(entity['status'])}.", 409)
        window_start, window_end = self._window(entity)
        tried = set(_csv(entity.get("tried_technicians")))
        eligible, rejected = self._rank(entity, window_start, window_end, correlation_id, tried)
        entity = self._transition(
            entity,
            m.MATCHING,
            "matched",
            {"eligible": [c["technician_id"] for c in eligible], "rejected": rejected},
            "agent",
            candidates=eligible,
        )
        return {
            "tracking_reference": tracking_token.upper(),
            "status": entity["status"],
            "candidates": [
                {
                    "technician": c["name"],
                    "outlook_status": c["outlook_status"],
                    "available_from": _local_str(c["window_start"]),
                    "available_until": _local_str(c["window_end"]),
                }
                for c in eligible
            ],
            "no_match_reasons": sorted({r["reason"] for r in rejected}) if not eligible else [],
        }

    # -- 3. availability (no request needed) -----------------------------------------
    def check_availability(
        self,
        service_type: str,
        date_text: str,
        postal_code: str | None,
        time_from: str | None,
        time_to: str | None,
        correlation_id: str,
        emergency: bool = False,
    ) -> dict:
        if service_type not in m.SERVICE_TYPES:
            raise m.WorkflowError("invalid_service_type", f"service_type must be one of {sorted(m.SERVICE_TYPES)}.")
        day = _parse_date(date_text)
        fh, fm = _parse_hhmm(time_from, "08:00")
        th, tm = _parse_hhmm(time_to, "20:00")
        window_start, window_end = toronto_local(day, fh, fm), toronto_local(day, th, tm)
        cache: dict = {}
        results = []
        for tech in self.technicians():
            item = {
                "technician": tech.get("name"),
                "skill_match": service_type in (tech.get("skills") or []),
                "area_match": True,
                "scheduled": None,
                "outlook_status": None,
                "available": False,
            }
            if not tech.get("active", True):
                item["reason"] = "inactive"
                results.append(item)
                continue
            if postal_code:
                from .matching import covers_area

                item["area_match"] = covers_area(tech, postal_code)
            overlap = scheduled_overlap(tech, window_start, window_end)
            item["scheduled"] = {"from": _local_str(overlap[0]), "to": _local_str(overlap[1])} if overlap else None
            status = self._outlook_status_for(tech, day, correlation_id, cache)
            item["outlook_status"] = status
            item["available"] = bool(
                item["skill_match"]
                and item["area_match"]
                and overlap
                and (status == "WORKING" or (status == "ON_CALL" and emergency))
            )
            if status == "ON_CALL":
                item["emergency_only"] = True
            results.append(item)
        return {
            "date": day.isoformat(),
            "timezone": "America/Toronto",
            "service_type": service_type,
            "window": {"from": _local_str(window_start), "to": _local_str(window_end)},
            "technicians": results,
        }

    # -- 4. dispatch (async) ----------------------------------------------------------
    def send_technician_request(self, tracking_token: str, phone: str, technician_name: str | None = None) -> dict:
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] not in (m.MATCHING, m.TECHNICIAN_DECLINED, m.TECHNICIAN_TIMED_OUT):
            raise m.WorkflowError(
                "invalid_state", "Run find_matching_technicians first, or the request is already in progress.", 409
            )
        return self._dispatch_next(entity, technician_name, actor="agent")

    def _still_available(self, candidate: dict, entity: dict, correlation_id: str, cache: dict) -> str | None:
        """Re-check one candidate's calendar right before texting them. Matching may be
        30 minutes old by the time a decline or timeout reaches the next candidate.
        Returns a reason to skip, or None. Fails open: if Outlook cannot be read, the
        technician's own reply and the check at confirmation still protect the booking."""
        if self.graph is None:
            return None
        tech = self.technician(candidate["technician_id"])
        if tech is None:
            return "unknown_technician"
        try:
            calendar_id = self._calendar_id(tech, correlation_id, cache)
            if not calendar_id:
                return "calendar_not_found"
            start, end = parse_iso(candidate["window_start"]), parse_iso(candidate["window_end"])
            assert start and end
            status, _, events = day_status(self.graph, calendar_id, start.date(), correlation_id)
        except (GraphError, OutlookAuthorizationError) as exc:
            logger.warning("DISPATCH_RECHECK_SKIPPED request=%s error=%s", entity["RowKey"][-8:], type(exc).__name__)
            return None
        if status in ("OFF", "SICK", "VACATION"):
            return f"outlook_{status.lower()}"
        if status == "ON_CALL" and not entity.get("is_emergency"):
            return "on_call_non_emergency"
        if first_free_slot(events, start, end, default_duration()) is None:
            return "fully_booked"
        return None

    def _dispatch_next(self, entity: dict, technician_name: str | None = None, actor: str = "system") -> dict:
        """Offer the job to the next technician(s). Routine jobs: one at a time.
        Emergencies: up to EMERGENCY_FANOUT at once, first useful reply wins."""
        tried = _csv(entity.get("tried_technicians"))
        skipped = _csv(entity.get("skipped_technicians"))
        candidates = [c for c in (entity.get("candidates") or []) if c["technician_id"] not in tried + skipped]
        if technician_name:
            candidates = [c for c in candidates if (c.get("name") or "").lower() == technician_name.lower()]
        emergency = bool(entity.get("is_emergency"))
        fanout = max(1, EMERGENCY_FANOUT) if emergency else 1
        correlation_id = new_id("dispatch")
        cache: dict = {}
        batch: list[dict] = []
        for candidate in candidates:
            if len(tried) + len(batch) >= MAX_TECHNICIAN_ATTEMPTS or len(batch) >= fanout:
                break
            tech = self.technician(candidate["technician_id"])
            reason = "no_sms_number" if not tech or not tech.get("phone") or tech.get("sms_opt_out") else None
            reason = reason or self._still_available(candidate, entity, correlation_id, cache)
            if reason:
                skipped.append(candidate["technician_id"])
                record_event(
                    self.store,
                    entity["RowKey"],
                    "candidate_skipped",
                    entity["status"],
                    entity["status"],
                    {"technician_id": candidate["technician_id"], "reason": reason},
                )
                continue
            assert tech is not None
            batch.append(tech)
        if not batch:
            return self.public_view(
                self._fail(
                    entity,
                    "no_technician_available",
                    {"tried": tried, "skipped": skipped},
                    skipped_technicians=",".join(skipped),
                ),
                include_token=False,
            )

        timeout = EMERGENCY_REPLY_TIMEOUT_MINUTES if emergency else REPLY_TIMEOUT_MINUTES
        expires_at = self.clock() + timedelta(minutes=timeout)
        ids = [t["RowKey"] for t in batch]
        attempts = [
            self._queue_sms(entity, "technician", "dispatch", t["phone"], technician_id=t["RowKey"], send_now=False)
            for t in batch
        ]
        updated = self._transition(
            entity,
            m.AWAITING_TECHNICIAN,
            "sms_queued",
            {"technician_ids": ids, "attempt_ids": attempts},
            actor,
            assigned_technician_id=ids[0] if len(ids) == 1 else "",
            offered_technicians=",".join(ids),
            tried_technicians=",".join([*tried, *ids]),
            skipped_technicians=",".join(skipped),
            expires_at=iso_utc(expires_at),
            clarifications_sent=0,
            proposed_start="",
            proposed_end="",
        )
        for attempt_id in attempts:
            self.queue.send(OUTBOUND_QUEUE, {"request_id": entity["RowKey"], "attempt_id": attempt_id})
        if emergency and not tried:
            logger.warning("EMERGENCY_DISPATCHED request=%s technicians=%d", entity["RowKey"][-8:], len(ids))
            area = entity.get("postal_fsa") or "Toronto area"
            self._notify_owner(
                updated, notices.owner_emergency(entity["reply_code"], entity["service_type"], area, len(ids))
            )
        view = self.public_view(updated, include_token=False)
        view["technician"] = batch[0].get("name") if len(batch) == 1 else None
        view["technicians_contacted"] = len(batch)
        view["reply_deadline"] = _local_str(expires_at)
        return view

    def sms_body(self, entity: dict, tech: dict) -> str:
        start, end = self._window(entity)
        area = entity.get("postal_fsa") or "Toronto area"
        return notices.technician_dispatch(
            entity["reply_code"], entity["service_type"], area, start, end, bool(entity.get("is_emergency"))
        )

    def process_outbound(self, message: dict) -> dict:
        """Queue handler: actually send the SMS. Idempotent per attempt."""
        request_id, attempt_id = message["request_id"], message["attempt_id"]
        attempt = self.store.get("SmsMessages", request_id, attempt_id)
        if attempt is None:
            raise m.WorkflowError("unknown_attempt", "Unknown SMS attempt.", 400)
        if attempt["status"] != "queued":
            return {"skipped": True, "status": attempt["status"]}  # retry after success: no double send
        entity = self._request(request_id)
        kind = attempt.get("kind") or "dispatch"
        recipient = attempt.get("recipient") or "technician"
        tech = self.technician(attempt["technician_id"]) if attempt.get("technician_id") else None

        def skip(status: str) -> dict:
            attempt.update(status=status, updated_at=iso_utc(self.clock()))
            self.store.update("SmsMessages", attempt)
            return {"skipped": True, "status": status}

        if kind == "dispatch":
            if (
                tech is None
                or entity["status"] != m.AWAITING_TECHNICIAN
                or tech["RowKey"] not in _csv(entity.get("offered_technicians"))
            ):
                return skip("cancelled")
            to_phone, body = tech["phone"], self.sms_body(entity, tech)
        elif recipient == "technician":
            if tech is None or tech.get("sms_opt_out"):
                return skip("opted_out")
            to_phone, body = tech["phone"], attempt.get("body") or ""
        elif recipient == "customer":
            to_phone, body = entity["customer_phone"], attempt.get("body") or ""
        else:
            owner = normalize_phone(os.environ.get("OWNER_ALERT_PHONE"))
            if not owner:
                return skip("no_recipient")
            to_phone, body = owner, attempt.get("body") or ""

        to_phone = os.environ.get("SMS_TEST_RECIPIENT_OVERRIDE") or to_phone
        result = self.sms.send(to_phone, body, entity["reply_code"])
        attempt.update(
            status=result.status,
            provider=result.provider,
            provider_message_id=result.provider_message_id or "",
            error=result.error or "",
            updated_at=iso_utc(self.clock()),
        )
        self.store.update("SmsMessages", attempt)
        record_event(
            self.store,
            request_id,
            "sms_sent" if result.ok else "sms_failed",
            entity["status"],
            entity["status"],
            {
                "attempt_id": attempt_id,
                "kind": kind,
                "recipient": recipient,
                "provider": result.provider,
                "status": result.status,
                "error": result.error,
            },
        )
        if not result.ok:
            logger.error(
                "SMS_DELIVERY_FAILURE request=%s recipient=%s kind=%s error=%s",
                request_id[-8:],
                recipient,
                kind,
                result.error,
            )
            if kind == "dispatch" and tech is not None:
                self._technician_out(entity, tech["RowKey"], "sms_failed")
        return {"sent": result.ok, "status": result.status}

    def _technician_out(self, entity: dict, technician_id: str, kind: str, actor: str = "system") -> dict:
        """A technician with an open offer said no, opted out or could not be reached. If
        others still hold the offer (emergency fan-out) keep waiting for them; otherwise
        move on to the next candidate."""
        remaining = [t for t in _csv(entity.get("offered_technicians")) if t != technician_id]
        if remaining:
            return self._touch(
                entity, kind, {"technician_id": technician_id}, actor, offered_technicians=",".join(remaining)
            )
        declined = self._transition(
            entity, m.TECHNICIAN_DECLINED, kind, {"technician_id": technician_id}, actor, offered_technicians=""
        )
        return self._dispatch_next(declined)

    # -- 5. inbound replies -------------------------------------------------------------
    def handle_inbound(self, inbound: InboundSms) -> dict:
        """Queue handler for a technician reply. Idempotent per provider message id.

        The id is checked first and claimed last: if this handler crashes half way, the
        queue retry still processes the message instead of dropping it as a duplicate.
        Every write below is either ETag-guarded or keyed on the message id."""
        idem_key = f"{inbound.provider}:{inbound.provider_message_id}"
        if idempotency_seen(self.store, idem_key, "inbound_sms"):
            logger.info("SMS_INBOUND_DUPLICATE provider_message_id=%s", mask_id(inbound.provider_message_id))
            return {"duplicate": True}
        result = self._handle_inbound(inbound)
        claim_idempotency(self.store, idem_key, "inbound_sms")
        return result

    def _handle_inbound(self, inbound: InboundSms) -> dict:
        techs = self.technicians_by_phone(inbound.from_phone)
        if not techs:
            logger.warning("SMS_INBOUND_UNKNOWN_SENDER from=%s", redact_phone(inbound.from_phone))
            return {"ignored": "unknown_sender"}

        today = self.clock().astimezone(TORONTO_TZ).date()
        interpretation = interpret_reply(inbound.body, today)
        if interpretation.intent == "opt_out":
            for tech in techs:  # everyone first, so no request is re-offered to the same number
                tech.update(sms_opt_out=True, updated_at=iso_utc(self.clock()))
                self.store.update("Technicians", tech)
                logger.warning("SMS_OPT_OUT technician=%s", tech["RowKey"])
            for tech in techs:
                for entity in self._offers_for(tech["RowKey"]):
                    self._technician_out(entity, tech["RowKey"], "technician_opted_out", "technician")
            return {"opt_out": True}

        match = self._correlate(techs, interpretation.reply_code)
        if match is None:
            self._store_inbound(None, techs[0], inbound, "uncorrelated")
            logger.warning("SMS_INBOUND_UNCORRELATED technician=%s", techs[0]["RowKey"])
            return {"ignored": "no_pending_request"}
        tech, entity = match

        window_start, window_end = self._window(entity)
        interpretation = interpret_reply(inbound.body, today, window_start, window_end)
        self._store_inbound(entity["RowKey"], tech, inbound, interpretation.intent)

        if interpretation.intent == "decline":
            self._technician_out(entity, tech["RowKey"], "technician_declined", "technician")
            return {"request": entity["RowKey"], "intent": "decline"}

        if interpretation.intent in ("accept", "propose"):
            start = interpretation.proposed_start or window_start
            return self._accept_offer(entity, tech, interpretation.intent, start, inbound)

        logger.info("SMS_INBOUND_UNINTERPRETED request=%s note=%s", entity["RowKey"][-8:], interpretation.note)
        self._clarify(entity, tech, interpretation.note)
        return {"request": entity["RowKey"], "intent": "unknown", "note": interpretation.note}

    def _clarify(self, entity: dict, tech: dict, reason: str) -> None:
        """Ask back instead of silently waiting for the timeout. Capped per request so a
        confused exchange cannot turn into an SMS loop that costs money."""
        sent = int(entity.get("clarifications_sent") or 0)
        if sent >= MAX_CLARIFICATIONS:
            logger.info("SMS_CLARIFICATION_CAPPED request=%s", entity["RowKey"][-8:])
            return
        window_start, window_end = self._window(entity)
        self._touch(
            entity,
            "clarification_requested",
            {"technician_id": tech["RowKey"], "reason": reason},
            clarifications_sent=sent + 1,
        )
        self._notify_technician(
            entity, tech["RowKey"], notices.technician_clarify(entity["reply_code"], window_start, window_end, reason)
        )

    def _accept_offer(self, entity: dict, tech: dict, intent: str, start: datetime, inbound: InboundSms) -> dict:
        """A technician said yes or offered a time. Put a tentative hold on their calendar
        so the slot cannot be taken while the customer decides, then ask the customer."""
        emergency = bool(entity.get("is_emergency"))
        window_start, window_end = self._window(entity)
        hold_event_id = ""
        correlation_id = new_id("hold")
        if self.graph is not None:
            try:
                calendar_id = self._calendar_id(tech, correlation_id)
                if calendar_id:
                    _, _, events = day_status(self.graph, calendar_id, start.date(), correlation_id)
                    if intent == "accept":
                        # "YES" means "the window works": take the first free slot in it
                        free = first_free_slot(events, window_start, window_end, default_duration())
                        if free is None:
                            self._clarify(entity, tech, "slot_busy")
                            return {"request": entity["RowKey"], "intent": "unknown", "note": "slot_busy"}
                        start = free
                    elif busy_in_window(events, start, start + default_duration()):
                        self._clarify(entity, tech, "slot_busy")
                        return {"request": entity["RowKey"], "intent": "unknown", "note": "slot_busy"}
                    hold = self._ensure_event(
                        calendar_id,
                        f"[NX HOLD] {m.SERVICE_TYPES[entity['service_type']]} - job {entity['reply_code']} "
                        f"({entity.get('postal_fsa') or 'Toronto'})",
                        f"Held for the customer to confirm. Job {entity['reply_code']}.",
                        start,
                        start + default_duration(),
                        transaction_id("hold", entity["RowKey"], inbound.provider_message_id),
                        correlation_id,
                        show_as="tentative",
                    )
                    hold_event_id = hold.get("id", "")
            except (GraphError, OutlookAuthorizationError) as exc:
                # no hold is a degraded mode, not a failure: confirmation re-checks the calendar anyway
                logger.warning("HOLD_NOT_CREATED request=%s error=%s", entity["RowKey"][-8:], type(exc).__name__)

        end = start + default_duration()
        hold_until = self.clock() + (
            timedelta(minutes=EMERGENCY_HOLD_MINUTES) if emergency else timedelta(hours=BOOKING_HOLD_HOURS)
        )
        proposal_id = new_id("prop")
        others = [t for t in _csv(entity.get("offered_technicians")) if t != tech["RowKey"]]
        for attempt in range(ACCEPT_ATTEMPTS):
            try:
                moved = self._transition(
                    entity,
                    m.TECHNICIAN_PROPOSED_TIME,
                    "technician_proposed",
                    {"technician_id": tech["RowKey"], "proposal_id": proposal_id, "start": start.isoformat()},
                    "technician",
                    assigned_technician_id=tech["RowKey"],
                    offered_technicians="",
                    proposed_start=start.isoformat(),
                    proposed_end=end.isoformat(),
                    hold_event_id=hold_event_id,
                    expires_at=iso_utc(hold_until),
                )
                break
            except ConcurrencyConflict:
                current = self._request(entity["RowKey"])
                same_offer = (
                    current["status"] == m.AWAITING_TECHNICIAN
                    and current["reply_code"] == entity["reply_code"]  # rescheduling issues a new code
                    and tech["RowKey"] in _csv(current.get("offered_technicians"))
                )
                if same_offer and attempt < ACCEPT_ATTEMPTS - 1:
                    # Something else on the request changed (say, a clarification for a message sent a
                    # second earlier). Try again here: a queue retry would find our own hold in the way.
                    entity = current
                    continue
                self._queue_event_delete(entity, hold_event_id, "lost_race")
                if current["status"] == m.AWAITING_TECHNICIAN:
                    raise  # let the queue retry with fresh state
                # another technician's reply won the same emergency job a moment earlier
                self._notify_technician(current, tech["RowKey"], notices.technician_job_taken(entity["reply_code"]))
                return {"request": entity["RowKey"], "intent": intent, "taken": True}
        self.store.insert(
            "Proposals",
            {
                "PartitionKey": entity["RowKey"],
                "RowKey": proposal_id,
                "technician_id": tech["RowKey"],
                "proposed_start": start.isoformat(),
                "proposed_end": end.isoformat(),
                "source_message_id": inbound.provider_message_id,
                "hold_event_id": hold_event_id,
                "created_at": iso_utc(self.clock()),
            },
        )
        for other in others:
            self._notify_technician(moved, other, notices.technician_job_taken(entity["reply_code"]))
        self._notify_customer(
            moved, notices.customer_time_proposed(tech.get("name") or "A technician", start, hold_until), "proposed"
        )
        return {"request": entity["RowKey"], "intent": intent, "proposed_start": start.isoformat()}

    def _offers_for(self, technician_id: str) -> list[dict]:
        """Requests where this technician holds an open SMS offer, newest first."""
        rows = self.store.query("ServiceRequests", f"PartitionKey eq 'request' and status eq '{m.AWAITING_TECHNICIAN}'")
        mine = [r for r in rows if technician_id in _csv(r.get("offered_technicians"))]
        return sorted(mine, key=lambda r: r.get("updated_at", ""), reverse=True)

    def _correlate(self, techs: list[dict], reply_code: str | None) -> tuple[dict, dict] | None:
        """The (technician, request) a reply is about: by reply code, else the newest open offer."""
        awaiting = [(tech, entity) for tech in techs for entity in self._offers_for(tech["RowKey"])]
        awaiting.sort(key=lambda pair: pair[1].get("updated_at", ""), reverse=True)
        if reply_code:
            for pair in awaiting:
                if pair[1].get("reply_code") == reply_code:
                    return pair
        return awaiting[0] if awaiting else None

    def record_delivery(self, provider: str, update: DeliveryUpdate) -> None:
        """Store a provider's delivery receipt on the message it is about."""
        message_id = _q(update.provider_message_id)
        for attempt in self.store.query("SmsMessages", f"provider_message_id eq '{message_id}'", limit=1):
            failed = update.status in ("failed", "undelivered")
            attempt.update(
                status=update.status or attempt.get("status"),
                error=str(update.error or ""),
                updated_at=iso_utc(self.clock()),
            )
            self.store.update("SmsMessages", attempt)
            (logger.error if failed else logger.info)(
                "SMS_DELIVERY_STATUS provider=%s status=%s error=%s request=%s",
                provider,
                update.status,
                update.error or "",
                attempt["PartitionKey"][-8:],
            )
            if failed:
                logger.error(
                    "SMS_DELIVERY_FAILURE request=%s technician=%s error=%s",
                    attempt["PartitionKey"][-8:],
                    attempt.get("technician_id"),
                    update.error,
                )

    def _store_inbound(self, request_id: str | None, tech: dict, inbound: InboundSms, intent: str) -> None:
        self.store.upsert(
            "SmsMessages",
            {
                "PartitionKey": request_id or "uncorrelated",
                # keyed on the provider id, so a retried handler overwrites instead of duplicating
                "RowKey": "in_" + sha256(f"{inbound.provider}:{inbound.provider_message_id}")[:32],
                "direction": "inbound",
                "technician_id": tech["RowKey"],
                "from_redacted": redact_phone(inbound.from_phone),
                "provider": inbound.provider,
                "provider_message_id": inbound.provider_message_id,
                "body": inbound.body[:320],
                "intent": intent,
                "status": "received",
                "created_at": inbound.received_at,
                "updated_at": iso_utc(self.clock()),
            },
        )

    # -- 6. expiry timer --------------------------------------------------------------------
    def expire_requests(self) -> dict:
        now_dt = self.clock()
        now = iso_utc(now_dt)
        expired = 0
        for status in (m.AWAITING_TECHNICIAN, m.TECHNICIAN_PROPOSED_TIME, m.AWAITING_CUSTOMER_CONFIRMATION):
            rows = self.store.query("ServiceRequests", f"PartitionKey eq 'request' and status eq '{status}'")
            for entity in rows:
                if not entity.get("expires_at") or entity["expires_at"] > now:
                    continue
                try:
                    if status == m.AWAITING_TECHNICIAN:
                        logger.warning(
                            "TECHNICIAN_TIMED_OUT request=%s technicians=%s",
                            entity["RowKey"][-8:],
                            entity.get("offered_technicians"),
                        )
                        moved = self._transition(
                            entity,
                            m.TECHNICIAN_TIMED_OUT,
                            "technician_timeout",
                            {"technician_ids": _csv(entity.get("offered_technicians"))},
                            offered_technicians="",
                        )
                        self._dispatch_next(moved)
                    else:
                        logger.warning("REQUEST_EXPIRED request=%s stage=%s", entity["RowKey"][-8:], status)
                        moved = self._transition(entity, m.EXPIRED, "customer_timeout", {}, expires_at="")
                        self._release_hold(entity, "customer_timeout")
                        if entity.get("assigned_technician_id"):
                            self._notify_technician(
                                moved,
                                entity["assigned_technician_id"],
                                notices.technician_hold_released(entity["reply_code"]),
                            )
                        self._notify_customer(moved, notices.customer_expired(), "expired")
                    expired += 1
                except ConcurrencyConflict:
                    continue
        # a confirm caller that crashed mid-way: hand the request back so the customer can retry
        for entity in self.store.query("ServiceRequests", f"PartitionKey eq 'request' and status eq '{m.CONFIRMING}'"):
            lease_until = parse_iso(entity.get("lease_until"))
            if lease_until and lease_until <= now_dt:
                with contextlib.suppress(ConcurrencyConflict):
                    self._transition(
                        entity, m.AWAITING_CUSTOMER_CONFIRMATION, "lease_expired", {}, lease_id="", lease_until=""
                    )
                    expired += 1
        return {"expired": expired}

    # -- 7. status ----------------------------------------------------------------------------
    def get_service_request_status(self, tracking_token: str, phone: str) -> dict:
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] == m.TECHNICIAN_PROPOSED_TIME:
            entity = self._transition(entity, m.AWAITING_CUSTOMER_CONFIRMATION, "proposal_presented", {}, "agent")
        return self.public_view(entity, include_token=True, token=tracking_token.upper())

    def public_view(self, entity: dict, include_token: bool, token: str | None = None) -> dict:
        tech = self.technician(entity["assigned_technician_id"]) if entity.get("assigned_technician_id") else None
        status = entity["status"]
        view = {
            "status": status,
            "status_text": m.CUSTOMER_STATUS_TEXT.get(status, status),
            "service_type": m.SERVICE_TYPES.get(entity["service_type"], entity["service_type"]),
            "service_date": entity.get("service_date"),
            "requested_window": {
                "from": _local_str(entity.get("window_start")),
                "to": _local_str(entity.get("window_end")),
            },
            "is_emergency": bool(entity.get("is_emergency")),
            "technician": (tech or {}).get("name")
            if status in (m.AWAITING_TECHNICIAN, *m.HOLD_STATES, m.CONFIRMED)
            else None,
            "proposed_time": None,
            "next_step": None,
        }
        if include_token and token:
            view["tracking_reference"] = token
        if status in (*m.HOLD_STATES, m.CONFIRMED) and entity.get("proposed_start"):
            view["proposed_time"] = {
                "start": _local_str(entity["proposed_start"]),
                "end": _local_str(entity["proposed_end"]),
                "spoken": _local_speech(entity["proposed_start"]),
            }
        if status in m.HOLD_STATES and entity.get("expires_at"):
            view["hold_expires"] = _local_str(entity["expires_at"])
        view["next_step"] = {
            m.NEW: "Find matching technicians.",
            m.MATCHING: "Send the request to a technician.",
            m.AWAITING_TECHNICIAN: "Wait for the technician's SMS reply; check back later with the tracking reference.",
            m.TECHNICIAN_DECLINED: "Another technician is being contacted.",
            m.TECHNICIAN_TIMED_OUT: "Another technician is being contacted.",
            m.TECHNICIAN_PROPOSED_TIME: "Ask the customer to confirm the proposed time.",
            m.AWAITING_CUSTOMER_CONFIRMATION: "Ask the customer to confirm the proposed time, then call confirm_booking.",
            m.CONFIRMING: "The booking is being written to the calendar; check the status again in a minute.",
            m.CONFIRMED: "Booked. The technician will arrive in the confirmed window. "
            "The customer can cancel_booking or reschedule_booking.",
            m.CANCELLED: "Nothing further.",
            m.EXPIRED: "The held time was released; offer to reschedule_booking or start a new request.",
            m.FAILED: "The office will call the customer back.",
        }.get(status)
        return view

    # -- 8. confirm ------------------------------------------------------------------------------
    def confirm_booking(self, tracking_token: str, phone: str, customer_accepts: bool, correlation_id: str) -> dict:
        """Write the booking to Outlook exactly once.

        1. Take a lease: AWAITING_CUSTOMER_CONFIRMATION -> CONFIRMING, ETag-guarded. Only one
           caller can make that move; everyone else sees CONFIRMING and backs off.
        2. Re-check the calendar, ignoring our own hold.
        3. Turn the hold into the booking (PATCH), or create the event with a deterministic
           transactionId, so a retry after a timeout cannot make a second event.
        4. Look again: if a conflicting event appeared meanwhile, the older one keeps the slot.
        5. CONFIRMING -> CONFIRMED with the lease's ETag. If that write loses, find out why
           and clean up instead of returning an internal error.
        """
        token = tracking_token.upper()
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] == m.CONFIRMED:
            return self.public_view(entity, include_token=True, token=token) | {
                "confirmed": True,
                "already_confirmed": True,
            }
        if entity["status"] == m.CONFIRMING:
            lease_until = parse_iso(entity.get("lease_until"))
            if lease_until and lease_until > self.clock():
                raise m.WorkflowError("confirmation_in_progress", "This booking is already being confirmed.", 409)
            # the previous caller crashed: take over (its event, if any, is found again by transactionId)
            entity = self._transition(
                entity, m.AWAITING_CUSTOMER_CONFIRMATION, "lease_expired", {}, lease_id="", lease_until=""
            )
        if entity["status"] == m.TECHNICIAN_PROPOSED_TIME:
            entity = self._transition(entity, m.AWAITING_CUSTOMER_CONFIRMATION, "proposal_presented", {}, "agent")
        if entity["status"] != m.AWAITING_CUSTOMER_CONFIRMATION:
            raise m.WorkflowError("invalid_state", "There is no proposed time waiting for confirmation.", 409)
        tech = self.technician(entity.get("assigned_technician_id") or "")
        start, end = parse_iso(entity.get("proposed_start")), parse_iso(entity.get("proposed_end"))
        if not tech or not start or not end:
            raise m.WorkflowError("invalid_proposal", "The proposal is incomplete; please contact the office.", 409)

        if not customer_accepts:
            return self._customer_declined_time(entity, tech, token)

        # 1. lease
        lease_id = new_id("lease")
        try:
            leased = self._transition(
                entity,
                m.CONFIRMING,
                "confirm_started",
                {},
                "customer",
                lease_id=lease_id,
                lease_until=iso_utc(self.clock() + timedelta(seconds=CONFIRM_LEASE_SECONDS)),
            )
        except ConcurrencyConflict:
            current = self._request(entity["RowKey"])
            if current["status"] == m.CONFIRMED:
                return self.public_view(current, include_token=True, token=token) | {
                    "confirmed": True,
                    "already_confirmed": True,
                }
            raise m.WorkflowError("confirmation_in_progress", "This booking is already being confirmed.", 409) from None

        def release(reason: str) -> None:
            """Give the request back to the customer after a failure that a retry may fix."""
            with contextlib.suppress(ConcurrencyConflict):
                self._transition(
                    leased,
                    m.AWAITING_CUSTOMER_CONFIRMATION,
                    "booking_failed",
                    {"reason": reason},
                    lease_id="",
                    lease_until="",
                )
            logger.error("BOOKING_FAILED request=%s reason=%s", entity["RowKey"][-8:], reason)

        if self.graph is None:
            release("graph_unavailable")
            raise m.WorkflowError(
                "booking_failed", "Calendar service is unavailable; the booking is not confirmed.", 503
            )

        hold_id = leased.get("hold_event_id") or ""
        try:
            # 2. re-check Outlook now
            calendar_id = self._calendar_id(tech, correlation_id)
            if not calendar_id:
                release("calendar_not_found")
                raise m.WorkflowError(
                    "booking_failed", "The technician's calendar is unavailable; the booking is not confirmed.", 503
                )
            status, _, events = day_status(self.graph, calendar_id, start.date(), correlation_id)
            if status in ("OFF", "SICK", "VACATION"):
                self._lost_technician(leased, tech, f"technician_{status.lower()}")
                raise m.WorkflowError(
                    "technician_unavailable",
                    "The technician is no longer available that day; another technician is being contacted.",
                    409,
                )
            # our own writes are not conflicts: the hold, or an event an earlier attempt created
            booking_txn = transaction_id("booking", entity["RowKey"], leased["proposed_start"])
            ours = {e["id"] for e in events if e.get("transactionId") == booking_txn and e.get("id")}
            if busy_in_window(events, start, end, ignore_ids=ours | ({hold_id} if hold_id else set())):
                self._slot_lost(leased, tech, "slot_taken")
                raise m.WorkflowError(
                    "slot_taken",
                    "That time was just taken on the technician's calendar; the technician was asked for another time.",
                    409,
                )
            # 3. write the event exactly once
            event = self._write_booking_event(leased, tech, calendar_id, start, end, token, correlation_id)
            event_id = event.get("id", "")
            # 4. a conflict that appeared while we were writing: the older event keeps the slot
            if self._lost_slot_after_write(calendar_id, event, start, end, correlation_id):
                self._queue_event_delete(leased, event_id, "conflict_after_create")
                self._slot_lost({**leased, "hold_event_id": ""}, tech, "conflict_after_create")
                raise m.WorkflowError(
                    "slot_taken",
                    "That time was just taken on the technician's calendar; the technician was asked for another time.",
                    409,
                )
        except (OutlookAuthorizationError, GraphError) as exc:
            release(type(exc).__name__)
            raise m.WorkflowError(
                "booking_failed", "The calendar could not be updated; the booking is not confirmed.", 503
            ) from exc

        # 5. confirm under our lease
        booking_id = "bk_" + sha256(f"{entity['RowKey']}:{event_id}")[:24]  # one row per event, even on retry
        self.store.upsert(
            "Bookings",
            {
                "PartitionKey": entity["RowKey"],
                "RowKey": booking_id,
                "technician_id": tech["RowKey"],
                "calendar_id": calendar_id,
                "graph_event_id": event_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "created_at": iso_utc(self.clock()),
            },
        )
        try:
            confirmed = self._transition(
                leased,
                m.CONFIRMED,
                "booked",
                {"booking_id": booking_id, "graph_event_id": mask_id(event_id, 8)},
                "customer",
                etag=leased.get("etag"),
                lease_id="",
                lease_until="",
                booking_id=booking_id,
                graph_event_id=event_id,
                hold_event_id="",
                expires_at="",
            )
        except ConcurrencyConflict:
            return self._resolve_lost_confirm(entity["RowKey"], event_id, token)
        logger.info("BOOKING_CONFIRMED request=%s technician=%s", entity["RowKey"][-8:], tech["RowKey"])
        self._notify_customer(
            confirmed, notices.customer_confirmed(tech.get("name") or "Your technician", start), "confirmed"
        )
        return self.public_view(confirmed, include_token=True, token=token) | {"confirmed": True}

    def _write_booking_event(
        self, entity: dict, tech: dict, calendar_id: str, start: datetime, end: datetime, token: str, cid: str
    ) -> dict:
        assert self.graph is not None
        subject = (
            f"[NX] {m.SERVICE_TYPES[entity['service_type']]} - {entity['customer_name'].split()[0]} "
            f"({entity.get('postal_fsa') or 'Toronto'})"
        )
        body = (
            f"{notices.brand()} job {entity['reply_code']}\nCustomer: {entity['customer_name']}\n"
            f"Phone: {entity['customer_phone']}\nAddress: {entity['address']}\nIssue: {entity['issue']}\n"
            f"Tracking: {token}"
        )
        hold_id = entity.get("hold_event_id") or ""
        if hold_id:
            try:
                return self.graph.update_event(
                    hold_id,
                    {
                        "subject": subject,
                        "body": {"contentType": "text", "content": body},
                        "showAs": "busy",
                        "location": {"displayName": entity["address"]},
                        "isReminderOn": True,
                        "reminderMinutesBeforeStart": 60,
                    },
                    cid,
                ) | {"id": hold_id}
            except GraphError as exc:
                if exc.status_code != 404:  # someone deleted the hold by hand: fall back to a new event
                    raise
        txn = transaction_id("booking", entity["RowKey"], entity["proposed_start"])
        return self._ensure_event(calendar_id, subject, body, start, end, txn, cid, location=entity["address"])

    def _lost_slot_after_write(
        self, calendar_id: str, event: dict, start: datetime, end: datetime, correlation_id: str
    ) -> bool:
        """True when another blocking event overlaps ours and is older (or equally old with
        a smaller id). Both writers apply the same rule, so exactly one of them yields."""
        assert self.graph is not None
        events = self.graph.calendar_view(calendar_id, start, end, correlation_id)
        ours = next((e for e in events if e.get("id") == event.get("id")), event)
        our_key = (str(ours.get("createdDateTime") or ""), str(ours.get("id") or ""))
        for other in blocking_overlaps(events, start, end, ignore_ids={str(event.get("id"))}):
            if (str(other.get("createdDateTime") or ""), str(other.get("id") or "")) < our_key:
                logger.warning("BOOKING_CONFLICT_AFTER_CREATE calendar=%s", mask_id(calendar_id))
                return True
        return False

    def _resolve_lost_confirm(self, request_id: str, event_id: str, token: str) -> dict:
        """Our final write lost the ETag race. Work out what happened instead of failing blind."""
        current = self._request(request_id)
        if current["status"] == m.CONFIRMED:
            if current.get("graph_event_id") != event_id:
                self._queue_event_delete(current, event_id, "duplicate_after_takeover")
            return self.public_view(current, include_token=True, token=token) | {
                "confirmed": True,
                "already_confirmed": True,
            }
        if current["status"] in m.TERMINAL_STATES:
            self._queue_event_delete(current, event_id, "request_closed_during_confirm")
            raise m.WorkflowError("invalid_state", "The request was closed while the booking was being written.", 409)
        # lease taken over or handed back by the timer; the event carries our transactionId or
        # is the hold, so the next confirm finds the same event instead of making a new one
        raise m.WorkflowError("confirmation_in_progress", "The booking is still being confirmed; check again.", 409)

    def _customer_declined_time(self, entity: dict, tech: dict, token: str) -> dict:
        window_start, window_end = self._window(entity)
        moved = self._transition(
            entity,
            m.AWAITING_TECHNICIAN,
            "customer_rejected_time",
            {"technician_id": tech["RowKey"]},
            "customer",
            proposed_start="",
            proposed_end="",
            hold_event_id="",
            offered_technicians=tech["RowKey"],
            clarifications_sent=0,
            expires_at=iso_utc(self.clock() + timedelta(minutes=REPLY_TIMEOUT_MINUTES)),
        )
        self._release_hold(entity, "customer_rejected_time")
        self._notify_technician(
            moved, tech["RowKey"], notices.technician_ask_new_time(entity["reply_code"], window_start, window_end)
        )
        return self.public_view(moved, include_token=True, token=token) | {"confirmed": False}

    def _slot_lost(self, entity: dict, tech: dict, reason: str) -> None:
        """The proposed slot is gone: ask the same technician for another time."""
        window_start, window_end = self._window(entity)
        moved = self._transition(
            entity,
            m.AWAITING_TECHNICIAN,
            reason,
            {"technician_id": tech["RowKey"]},
            proposed_start="",
            proposed_end="",
            hold_event_id="",
            lease_id="",
            lease_until="",
            offered_technicians=tech["RowKey"],
            clarifications_sent=0,
            expires_at=iso_utc(self.clock() + timedelta(minutes=REPLY_TIMEOUT_MINUTES)),
        )
        self._release_hold(entity, reason)
        self._notify_technician(
            moved, tech["RowKey"], notices.technician_ask_new_time(entity["reply_code"], window_start, window_end)
        )
        self._notify_customer(moved, notices.customer_slot_lost(), reason)

    def _lost_technician(self, entity: dict, tech: dict, reason: str) -> None:
        """The technician is now off that day: release the hold and try the next one."""
        moved = self._transition(
            entity,
            m.TECHNICIAN_DECLINED,
            reason,
            {"technician_id": tech["RowKey"]},
            proposed_start="",
            proposed_end="",
            hold_event_id="",
            lease_id="",
            lease_until="",
            offered_technicians="",
        )
        self._release_hold(entity, reason)
        self._dispatch_next(moved)

    # -- 9. cancel and reschedule ----------------------------------------------------------------
    def _close_out_technicians(self, entity: dict, message: str) -> None:
        """Tell whoever is holding or working this job that it changed."""
        if entity["status"] == m.AWAITING_TECHNICIAN:
            for technician_id in _csv(entity.get("offered_technicians")):
                self._notify_technician(entity, technician_id, message)
        elif entity.get("assigned_technician_id") and entity["status"] in (*m.HOLD_STATES, m.CONFIRMED):
            self._notify_technician(entity, entity["assigned_technician_id"], message)

    def _remove_calendar_entries(self, entity: dict, reason: str) -> None:
        self._release_hold(entity, reason)
        if entity["status"] == m.CONFIRMED and entity.get("graph_event_id"):
            self._queue_event_delete(entity, entity["graph_event_id"], reason)
            booking = self.store.get("Bookings", entity["RowKey"], entity.get("booking_id") or "")
            if booking:
                self.store.update("Bookings", {**booking, "cancelled_at": iso_utc(self.clock()), "reason": reason})

    def cancel_booking(self, tracking_token: str, phone: str) -> dict:
        """Cancel a request at any open stage, including a confirmed booking."""
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] in m.TERMINAL_STATES:
            raise m.WorkflowError("invalid_state", "This request can no longer be cancelled.", 409)
        if entity["status"] == m.CONFIRMING:
            raise m.WorkflowError(
                "confirmation_in_progress", "The booking is being written right now; try again in a minute.", 409
            )
        start = parse_iso(entity.get("proposed_start"))
        moved = self._transition(
            entity,
            m.CANCELLED,
            "customer_cancelled",
            {"from": entity["status"]},
            "customer",
            expires_at="",
            offered_technicians="",
            hold_event_id="",
        )
        self._remove_calendar_entries(entity, "customer_cancelled")
        self._close_out_technicians(entity, notices.technician_job_cancelled(entity["reply_code"], start))
        self._notify_customer(moved, notices.customer_cancelled(start), "cancelled")
        return self.public_view(moved, include_token=True, token=tracking_token.upper()) | {"cancelled": True}

    cancel_request = cancel_booking  # older name

    def reschedule_booking(
        self,
        tracking_token: str,
        phone: str,
        preferred_date: str,
        preferred_time_from: str | None,
        preferred_time_to: str | None,
        correlation_id: str,
    ) -> dict:
        """Move a request (confirmed or still open) to a new window.

        Matching runs first and changes nothing: if nobody can do the new window the
        current booking stays exactly as it is. Only then is the old slot released and the
        job offered again, the previous technician first when they can do the new time."""
        entity = self._request_by_token(tracking_token, phone)
        if entity["status"] in m.TERMINAL_STATES:
            raise m.WorkflowError("invalid_state", "This request is closed; please start a new request.", 409)
        if entity["status"] == m.CONFIRMING:
            raise m.WorkflowError(
                "confirmation_in_progress", "The booking is being written right now; try again in a minute.", 409
            )
        window_start, window_end = _parse_window(preferred_date, preferred_time_from, preferred_time_to)
        if window_end < self.clock():
            raise m.WorkflowError("window_in_past", "The requested time window is already in the past.")
        eligible, rejected = self._rank(entity, window_start, window_end, correlation_id, set())
        if not eligible:
            raise m.WorkflowError(
                "no_availability",
                "No technician is available in that window; the current booking is unchanged. "
                f"Reasons: {', '.join(sorted({r['reason'] for r in rejected}))}.",
                409,
            )
        previous = entity.get("assigned_technician_id")
        eligible.sort(key=lambda c: c["technician_id"] != previous)  # stable: keeps the ranking otherwise
        start = parse_iso(entity.get("proposed_start"))
        moved = self._transition(
            entity,
            m.MATCHING,
            "customer_rescheduled",
            {"from": entity["status"], "eligible": [c["technician_id"] for c in eligible]},
            "customer",
            service_date=window_start.date().isoformat(),
            window_start=window_start.isoformat(),
            window_end=window_end.isoformat(),
            candidates=eligible,
            tried_technicians="",
            skipped_technicians="",
            offered_technicians="",
            assigned_technician_id="",
            proposed_start="",
            proposed_end="",
            hold_event_id="",
            booking_id="",
            graph_event_id="",
            expires_at="",
            clarifications_sent=0,
            reply_code=new_reply_code(),  # stale replies about the old time cannot match the new offer
        )
        self._remove_calendar_entries(entity, "customer_rescheduled")
        self._close_out_technicians(entity, notices.technician_job_moved(entity["reply_code"], start))
        view = self._dispatch_next(moved, actor="customer")
        return view | {"tracking_reference": tracking_token.upper(), "rescheduled": True}
