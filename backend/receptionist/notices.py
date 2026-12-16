"""Text of every SMS the system sends, in one place.

Rules for all of them: no customer name, phone or street address goes to a
technician by SMS (the calendar event carries those); no tracking reference goes
anywhere by SMS (only its hash is stored, and the customer already has it); keep
each message to two SMS segments or less.
"""

from __future__ import annotations

import os
from datetime import datetime

from .models import SERVICE_TYPES
from .util import to_toronto

SERVICE_NAMES = SERVICE_TYPES  # display names, defined once in models


def brand() -> str:
    return os.environ.get("BRAND_NAME", "Nexroza Plumbing")


def _short_brand() -> str:
    return brand().split()[0]


def _day(value: datetime) -> str:
    return to_toronto(value).strftime("%a %b %d").replace(" 0", " ")


def _clock(value: datetime) -> str:
    return to_toronto(value).strftime("%I:%M %p").lstrip("0")


def _window(start: datetime, end: datetime) -> str:
    return f"{_day(start)} between {_clock(start)} and {_clock(end)}"


# --------------------------------------------------------------------------- #
# Technician
# --------------------------------------------------------------------------- #


def technician_dispatch(code: str, service_type: str, area: str, start: datetime, end: datetime, urgent: bool) -> str:
    prefix = "URGENT " if urgent else ""
    return (
        f"{prefix}{_short_brand()} job {code}: {SERVICE_NAMES.get(service_type, service_type)} in {area} "
        f"on {_window(start, end)}. "
        f"Reply YES, a time (e.g. 5:30 PM), or NO. Reply STOP to opt out."
    )


def technician_clarify(code: str, start: datetime, end: datetime, reason: str) -> str:
    why = {
        "time outside requested window": "That time is outside the customer's window.",
        "time on another day": "That looks like a different day.",
        "slot_busy": "Your calendar is already busy at that time.",
    }.get(reason, "Sorry, we could not read that reply.")
    return (
        f"{_short_brand()} job {code}: {why} Reply YES for {_window(start, end)}, "
        f"a time in that window (e.g. {_clock(start)}), or NO."
    )


def technician_ask_new_time(code: str, start: datetime, end: datetime) -> str:
    return (
        f"{_short_brand()} job {code}: the customer can't make the time you offered. "
        f"Reply with another time on {_window(start, end)}, or NO."
    )


def technician_job_taken(code: str) -> str:
    return f"{_short_brand()} job {code} has been taken by another technician. No reply needed, thank you."


def technician_job_cancelled(code: str, start: datetime | None) -> str:
    when = f" on {_day(start)} at {_clock(start)}" if start else ""
    return f"{_short_brand()} job {code}{when} was cancelled by the customer. It is removed from your calendar."


def technician_job_moved(code: str, start: datetime | None) -> str:
    when = f" on {_day(start)} at {_clock(start)}" if start else ""
    return (
        f"{_short_brand()} job {code}{when} is being moved to a new time by the customer. "
        f"It is removed from your calendar; you may get a new request for it."
    )


# --------------------------------------------------------------------------- #
# Customer (only when they gave SMS consent)
# --------------------------------------------------------------------------- #


def customer_time_proposed(technician: str, start: datetime, hold_until: datetime) -> str:
    return (
        f"{brand()}: {technician} can come on {_day(start)} at {_clock(start)}. "
        f"To confirm, return to our website chat with your tracking reference. "
        f"We hold this time until {_day(hold_until)} {_clock(hold_until)}."
    )


def customer_confirmed(technician: str, start: datetime) -> str:
    return f"{brand()}: booked. {technician} will arrive {_day(start)} at {_clock(start)}. Reply STOP to opt out."


def customer_cancelled(start: datetime | None) -> str:
    when = f" for {_day(start)} at {_clock(start)}" if start else ""
    return f"{brand()}: your service request{when} is cancelled. Contact us any time to book again."


def customer_failed() -> str:
    return (
        f"{brand()}: we could not schedule a technician automatically for your request. Our office will call you back."
    )


def customer_expired() -> str:
    return (
        f"{brand()}: the time we held for you was not confirmed and has been released. "
        f"Visit our website chat to book a new time."
    )


def customer_slot_lost() -> str:
    return (
        f"{brand()}: the proposed time is no longer free, so we asked the technician for another time. "
        f"We will text you when there is a new time."
    )


# --------------------------------------------------------------------------- #
# Owner
# --------------------------------------------------------------------------- #


def technician_hold_released(code: str) -> str:
    return f"{_short_brand()} job {code}: the customer did not confirm, so the time you offered is released."


def owner_emergency(code: str, service_type: str, area: str, technicians: int) -> str:
    return (
        f"{_short_brand()} EMERGENCY job {code}: {SERVICE_NAMES.get(service_type, service_type)} in {area}. "
        f"Texting {technicians} technician(s) now. Check the operator view if nobody answers in minutes."
    )
