# 0007. Booking lifecycle: holds, customer notices, cancel and reschedule, emergencies

- Status: Accepted
- Date: 2026-12-16

## Context

Following one request end to end showed gaps a real client would hit in the first
week: the customer was never told anything happened; a proposed time was not held,
so it could be taken during the 12-hour confirmation window; a confirmed booking
could not be cancelled or moved; the next technician after a decline was texted
from a 30-minute-old match without checking their calendar; and emergencies went
through the same one-at-a-time, 30-minute flow as a dripping tap. `expired` meant
both "technician did not answer, try the next one" and "customer did not confirm,
give up", and it had outgoing transitions while being listed as terminal, so the
poison handler skipped it.

## Decision

- **States.** `technician_timed_out` (retryable) and `expired` (terminal: the
  customer's hold ran out) are separate. Terminal states are `cancelled`,
  `expired`, `failed`; `confirmed` can move to `cancelled` or back to `matching`.
- **Tentative hold.** When a technician says yes or offers a time, a tentative
  `[NX HOLD]` event (no customer details) is put on their calendar. Other requests
  see it as busy. Confirmation turns it into the booking; decline, expiry, cancel
  and reschedule delete it through a retried `calendar-ops` queue. If Outlook is
  down the proposal goes ahead without a hold; confirmation re-checks anyway.
- **Customer notices** by SMS, only with `sms_consent`: time proposed, booked,
  slot lost, could not be scheduled, hold released, cancelled. No tracking
  reference is ever texted (only its hash is stored). Without consent, the skip
  is recorded in the request history.
- **Cancel and reschedule** are agent tools behind the same reference-plus-phone
  check. Reschedule runs matching for the new window first and changes nothing if
  nobody can do it; otherwise it releases the old time ("break before make"),
  issues a new reply code so stale replies cannot match, and offers the job again
  with the previous technician first.
- **Re-check before each dispatch.** The next candidate's calendar is read again;
  anyone now off, sick, on vacation, on call for a routine job, or without a free
  two-hour slot in the window is skipped. If Outlook cannot be read, dispatch goes
  ahead (fail open), because the technician's reply and the confirm step check again.
- **Emergency fast path.** Up to `EMERGENCY_FANOUT` (2) technicians are texted at
  once with an `URGENT` prefix and a 5-minute deadline; the first useful reply wins
  (ETag), the others are told the job is taken; the owner gets an SMS when
  `OWNER_ALERT_PHONE` is set; the hold lasts 60 minutes. The expiry timer runs
  every minute so a 5-minute deadline is not doubled.

## Alternatives considered

- Email for customers without SMS consent — needs the customer's email (not
  collected) and the `Mail.Send` scope on the owner's account.
- "Make before break" reschedule (keep the old booking until the new one is
  confirmed) — kinder to the customer, but one request would carry two live times
  and two calendar entries; the availability check before releasing covers the
  common failure. Noted for later.
- Fan out to every technician for emergencies — faster, but texts people who are
  not needed and makes "job taken" spam; two at once is the compromise.
- Per-request delayed queue messages instead of a one-minute sweep — exact and
  scan-free; planned with the transactional outbox work.

## Consequences

- More SMS per request, so more cost: capped by consent, by `MAX_CLARIFICATIONS`,
  and by sending notices only at state changes.
- Technician offers are now tracked in `offered_technicians` (one or more), and
  replies are correlated by an open offer rather than `assigned_technician_id`.
- Workflow tuning gained settings (`EMERGENCY_*`, `CONFIRM_LEASE_SECONDS`,
  `MAX_CLARIFICATIONS`, `OWNER_ALERT_PHONE`, `BRAND_NAME`), exposed as Bicep
  parameters.

## Interview question this answers

"What happens after the chat ends?" — The server owns the rest of the lifecycle.
The technician's yes puts a tentative hold on their calendar so the slot cannot
vanish while the customer decides; the customer is texted at each step instead of
having to come back and ask; they can cancel or move the booking through the same
verified tools; and emergencies go to two on-call technicians at once with a
five-minute deadline and an alert to the owner. Every one of those is a state
transition with a test, not a promise in the prompt.
