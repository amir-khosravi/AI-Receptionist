"""Interpret technician SMS replies: accept / decline / propose time / opt-out.

Deliberately deterministic: a text message from outside never reaches a model that
can call tools, so it cannot be prompt-injected. When a reply is not clear, the
answer is ``unknown`` and the workflow asks the technician again by SMS.

Rules, each one a bug that was reproduced first:

* the **last** time in a reply wins ("Can't do 5, 7 works" means 7);
* a time that is negated is dropped ("can't do 5", "5 doesn't work");
* a bare hour is read inside the requested window ("7" in a 4-8 PM window is 7 PM);
* a time outside the window, or on another day, is never proposed: it is ``unknown``
  with a note, so the technician is asked again;
* "today", "tomorrow" and weekday names move the day ("Yes 10am tomorrow");
* "not available" is a decline, not an accept that happens to contain "available".

Examples: "Yes", "Y", "OK", "No", "Can't", "I can do 5:30 PM", "Available after 6",
"5pm works", "17:30", "STOP", "R-AB12 yes 5:30", "tomorrow 9am".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .util import TORONTO_TZ

OPT_OUT_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
DECLINE_PATTERNS = re.compile(
    r"\b(no|nope|can'?t|cannot|can not|unable|not available|unavailable|busy|decline|pass|not today|sorry)\b",
    re.IGNORECASE,
)
ACCEPT_PATTERNS = re.compile(
    r"\b(yes|yep|yeah|y|ok|okay|sure|confirm|confirmed|accept|available|can do|i can|works|fine|good)\b", re.IGNORECASE
)
TIME_PATTERN = re.compile(
    r"\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ampm>am|pm|a\.m\.|p\.m\.)?(?![\w:])(?!\s*(?:min|minutes|hours?|hrs?)\b)",
    re.IGNORECASE,
)
AFTER_BEFORE_TIME = re.compile(r"\b(after|from)\s*$", re.IGNORECASE)
NEGATION_BEFORE_TIME = re.compile(
    r"\b(can'?t|cannot|can not|not|no|won'?t)\s+(?:do|make|be there|come|at|by)?\s*(?:at|by)?\s*$", re.IGNORECASE
)
NEGATION_AFTER_TIME = re.compile(
    r"^\s*(?:is\s+)?(doesn'?t|does not|won'?t|isn'?t|is not|not|no good|is bad|bad)\b", re.IGNORECASE
)
CODE_PATTERN = re.compile(r"\b(?:R-)?([A-HJ-NP-Z2-9]{4})\b")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_PATTERN = re.compile(r"\b(today|tonight|tomorrow|tmrw|tmr|" + "|".join(WEEKDAYS) + r")\b", re.IGNORECASE)
LONG_REPLY_WORDS = 8

# Notes the workflow turns into a clarification SMS.
NOTE_OUTSIDE_WINDOW = "time outside requested window"
NOTE_WRONG_DAY = "time on another day"
NOTE_UNCLEAR = "could not interpret"
NOTE_MIXED = "both yes and no"
NOTE_LONG = "long message without a clear answer"


@dataclass
class ReplyInterpretation:
    intent: str  # accept | decline | propose | opt_out | unknown
    proposed_start: datetime | None  # Toronto-aware
    reply_code: str | None
    note: str


def _hour_options(h: int, ampm: str | None) -> list[int]:
    """Possible 24h hours for what was written, most likely first."""
    ampm = (ampm or "").replace(".", "").lower()
    if ampm == "pm":
        return [h + 12 if h < 12 else 12]
    if ampm == "am":
        return [0 if h == 12 else h]
    if h == 0 or h >= 13:
        return [h]  # unambiguous 24-hour time
    if h == 12:
        return [12]
    # a bare "5" from a plumber during the day means afternoon; "9" means morning
    return [h + 12, h] if h <= 6 else [h, h + 12]


def _resolve_day(text: str, today: date, service_day: date) -> date:
    matches = list(DAY_PATTERN.finditer(text))
    if not matches:
        return service_day
    word = matches[-1].group(1).lower()
    if word in ("today", "tonight"):
        return today
    if word in ("tomorrow", "tmrw", "tmr"):
        return today + timedelta(days=1)
    target = WEEKDAYS.index(word)
    return today + timedelta(days=(target - today.weekday()) % 7)


def _times(text: str, reply_code: str | None) -> list[tuple[re.Match[str], bool]]:
    """Every time written in the reply that is not negated, as (match, is_after)."""
    found: list[tuple[re.Match[str], bool]] = []
    previous_end = 0
    for match in TIME_PATTERN.finditer(text):
        before = text[previous_end : match.start()]
        after = text[match.end() : match.end() + 20]
        previous_end = match.end()
        if reply_code and match.group(0).strip().upper() in reply_code:
            continue
        h, m = int(match.group("h")), int(match.group("m") or 0)
        if h > 23 or m > 59:
            continue
        if NEGATION_BEFORE_TIME.search(before) or NEGATION_AFTER_TIME.search(after):
            continue
        found.append((match, bool(AFTER_BEFORE_TIME.search(before))))
    return found


def _pick_time(
    match: re.Match[str], is_after: bool, day: date, window_start: datetime | None, window_end: datetime | None
) -> datetime:
    h, m = int(match.group("h")), int(match.group("m") or 0)
    options = [
        datetime.combine(day, time(hour, m), tzinfo=TORONTO_TZ) for hour in _hour_options(h, match.group("ampm"))
    ]
    chosen = options[0]
    if window_start and window_end:
        inside = [o for o in options if window_start <= o < window_end]
        # "after 6" in a 4-8 PM window: 6 PM is the earliest start that fits
        after_fit = [o for o in options if is_after and o < window_end and window_start.date() == day]
        if inside:
            chosen = inside[0]
        elif after_fit:
            chosen = max(after_fit[0], window_start)
    return chosen


def interpret_reply(
    body: str,
    today: date,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> ReplyInterpretation:
    """Interpret one SMS. ``today`` is the Toronto date the reply arrived; the window is
    the customer's requested window (its date is the service day)."""
    text = (body or "").strip()
    words = text.lower().split()
    code_match = CODE_PATTERN.search(text.upper())
    reply_code = code_match.group(1) if code_match else None

    first_word = re.sub(r"[^a-z]", "", words[0]) if words else ""
    if first_word in OPT_OUT_WORDS and len(words) <= 2:
        return ReplyInterpretation("opt_out", None, reply_code, "opt-out keyword")

    service_day = window_start.astimezone(TORONTO_TZ).date() if window_start else today
    day = _resolve_day(text, today, service_day)
    times = _times(text, reply_code)
    without_declines = DECLINE_PATTERNS.sub(" ", text)
    declines = bool(DECLINE_PATTERNS.search(text))
    accepts = bool(ACCEPT_PATTERNS.search(without_declines))

    if times:
        match, is_after = times[-1]  # the last time written is the one meant
        proposed = _pick_time(match, is_after, day, window_start, window_end)
        if window_start and window_end:
            if day != service_day:
                return ReplyInterpretation("unknown", None, reply_code, NOTE_WRONG_DAY)
            if not (window_start <= proposed < window_end):
                return ReplyInterpretation("unknown", None, reply_code, NOTE_OUTSIDE_WINDOW)
        return ReplyInterpretation("propose", proposed, reply_code, "time proposed")

    if window_start and day != service_day and (accepts or declines):
        if declines and not accepts:
            return ReplyInterpretation("decline", None, reply_code, "decline keyword")
        return ReplyInterpretation("unknown", None, reply_code, NOTE_WRONG_DAY)
    if declines and accepts:
        return ReplyInterpretation("unknown", None, reply_code, NOTE_MIXED)
    if declines:
        return ReplyInterpretation("decline", None, reply_code, "decline keyword")
    if accepts:
        if len(words) > LONG_REPLY_WORDS:
            # long free text without a time is not a clear acceptance (also blunts injected instructions)
            return ReplyInterpretation("unknown", None, reply_code, NOTE_LONG)
        return ReplyInterpretation("accept", window_start, reply_code, "accepted requested window")
    return ReplyInterpretation("unknown", None, reply_code, NOTE_UNCLEAR)


def default_duration() -> timedelta:
    return timedelta(hours=2)
