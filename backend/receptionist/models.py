"""Service-request state machine and domain errors."""

from __future__ import annotations


class WorkflowError(Exception):
    """Safe, customer-presentable error with a stable code."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


class InvalidTransition(WorkflowError):
    def __init__(self, current: str, target: str):
        super().__init__("invalid_transition", f"Cannot move a request from {current} to {target}.", 409)
        self.current = current
        self.target = target


# Request states -------------------------------------------------------------
NEW = "new"
MATCHING = "matching"
AWAITING_TECHNICIAN = "awaiting_technician"
TECHNICIAN_DECLINED = "technician_declined"
# The technician did not answer in time. Retryable: the next technician is tried.
TECHNICIAN_TIMED_OUT = "technician_timed_out"
TECHNICIAN_PROPOSED_TIME = "technician_proposed_time"
AWAITING_CUSTOMER_CONFIRMATION = "awaiting_customer_confirmation"
# One caller holds a short lease and is writing the Outlook event. Nobody else may.
CONFIRMING = "confirming"
CONFIRMED = "confirmed"
CANCELLED = "cancelled"
# The customer did not confirm a proposed time before the hold ran out. Terminal.
EXPIRED = "expired"
FAILED = "failed"

STATES = {
    NEW,
    MATCHING,
    AWAITING_TECHNICIAN,
    TECHNICIAN_DECLINED,
    TECHNICIAN_TIMED_OUT,
    TECHNICIAN_PROPOSED_TIME,
    AWAITING_CUSTOMER_CONFIRMATION,
    CONFIRMING,
    CONFIRMED,
    CANCELLED,
    EXPIRED,
    FAILED,
}
# No way out. CONFIRMED is not here: a booking can still be cancelled or rescheduled.
TERMINAL_STATES = {CANCELLED, EXPIRED, FAILED}

# Allowed transitions. Anything not listed is rejected.
TRANSITIONS: dict[str, set[str]] = {
    NEW: {MATCHING, CANCELLED, FAILED},
    MATCHING: {AWAITING_TECHNICIAN, MATCHING, CANCELLED, FAILED},
    AWAITING_TECHNICIAN: {
        TECHNICIAN_PROPOSED_TIME,
        TECHNICIAN_DECLINED,
        TECHNICIAN_TIMED_OUT,
        MATCHING,  # rescheduled by the customer before anyone answered
        CANCELLED,
        FAILED,
    },
    # a decline or a timeout re-enters dispatch for the next technician
    TECHNICIAN_DECLINED: {AWAITING_TECHNICIAN, MATCHING, CANCELLED, FAILED},
    TECHNICIAN_TIMED_OUT: {AWAITING_TECHNICIAN, MATCHING, CANCELLED, FAILED},
    TECHNICIAN_PROPOSED_TIME: {AWAITING_CUSTOMER_CONFIRMATION, MATCHING, CANCELLED, EXPIRED, FAILED},
    AWAITING_CUSTOMER_CONFIRMATION: {
        CONFIRMING,
        AWAITING_TECHNICIAN,  # customer declined the time: ask the same technician again
        TECHNICIAN_DECLINED,  # technician became unavailable before the booking was written
        MATCHING,
        CANCELLED,
        EXPIRED,
        FAILED,
    },
    CONFIRMING: {
        CONFIRMED,
        AWAITING_CUSTOMER_CONFIRMATION,  # Graph failed or the lease ran out: the customer may retry
        AWAITING_TECHNICIAN,  # the slot was taken: ask the technician for another time
        TECHNICIAN_DECLINED,  # technician is now OFF/SICK/VACATION
        FAILED,
    },
    CONFIRMED: {CANCELLED, MATCHING},  # cancel, or reschedule to a new window
    CANCELLED: set(),
    EXPIRED: set(),
    FAILED: set(),
}

# States in which a technician may still be holding an open SMS offer.
OFFER_OPEN_STATES = {AWAITING_TECHNICIAN}
# States in which a time is held on the technician's calendar for the customer.
HOLD_STATES = {TECHNICIAN_PROPOSED_TIME, AWAITING_CUSTOMER_CONFIRMATION, CONFIRMING}


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, set())


def assert_transition(current: str, target: str) -> None:
    if not can_transition(current, target):
        raise InvalidTransition(current, target)


# Customer-facing wording (never leaks internals)
CUSTOMER_STATUS_TEXT = {
    NEW: "received",
    MATCHING: "finding a technician",
    AWAITING_TECHNICIAN: "waiting for a technician to confirm",
    TECHNICIAN_DECLINED: "finding another technician",
    TECHNICIAN_TIMED_OUT: "no technician reply yet - we are trying another technician",
    TECHNICIAN_PROPOSED_TIME: "a technician proposed a time",
    AWAITING_CUSTOMER_CONFIRMATION: "waiting for your confirmation of the proposed time",
    CONFIRMING: "your booking is being written to the calendar",
    CONFIRMED: "confirmed",
    CANCELLED: "cancelled",
    EXPIRED: "the proposed time was not confirmed in time and has been released",
    FAILED: "could not be scheduled automatically - the office will follow up",
}

SERVICE_TYPES = {
    "general_plumbing": "General plumbing",
    "drain_services": "Drain services",
    "water_heaters": "Water heaters",
}
