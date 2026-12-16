# 0005. Confirm bookings with a lease and idempotent calendar writes

- Status: Accepted
- Date: 2026-12-16

## Context

`confirm_booking` wrote a `confirm_lock` value with an ETag but never read it
back. If caller A took the lock and was waiting on Microsoft Graph, caller B read
the row (still `awaiting_customer_confirmation`), took its own lock with the new
ETag, created a second Outlook event and confirmed. A then hit an unhandled
`ConcurrencyConflict` and returned `internal_error`, although its event existed.
A probe reproduced two events for one booking. The old concurrency test passed
only because all four threads read the row before anyone wrote.

Two more failure modes sit next to it. A Graph `POST` can time out after the
event was created, so a plain retry makes a duplicate. And two writers for the
same technician (or a human in Outlook) can each pass the free-slot check and
both write.

## Decision

1. **A `confirming` state with a lease.** Confirmation moves
   `awaiting_customer_confirmation → confirming` with an ETag-guarded write that
   stores `lease_id` and `lease_until` (`CONFIRM_LEASE_SECONDS`, 120). Only one
   caller can make that move; anyone who sees `confirming` with a live lease gets
   `confirmation_in_progress`. A lease that ran out (the caller crashed) is handed
   back by the expiry timer or taken over by the next caller.
2. **Idempotent writes.** The proposed time is already a tentative hold on the
   technician's calendar (see ADR 0007), so confirming is a `PATCH` of that event,
   which is idempotent by nature. When there is no hold, the event is created with
   a deterministic Graph `transactionId` (UUIDv5 of request id and proposed start),
   so a retried create returns the first event. If Graph answers a repeat with a
   conflict instead, the event is found again by its `transactionId`.
3. **Check after writing.** After the write the calendar is read again. If
   another blocking event overlaps ours and is older (by `createdDateTime`, then
   id), we yield: our event is deleted through the `calendar-ops` queue and the
   technician is asked for another time. Both writers apply the same rule, so
   exactly one yields.
4. **Resolve a lost final write.** If `confirming → confirmed` loses its ETag
   race, the code re-reads the row: already confirmed with the same event means
   success; confirmed with another event means delete ours; closed means delete
   ours and say so. It never returns a blind internal error.

## Alternatives considered

- Keep the lock field but check it — still a lock that a crashed caller never
  releases; it needs an expiry, which is what a lease is.
- A blob lease or a distributed lock service — a second system to keep
  consistent with the row; the row's ETag already gives compare-and-swap.
- Rely on `transactionId` alone — prevents duplicate events from retries but not
  two callers confirming at once, and it says nothing about another writer.
- Serialize all confirmations through a queue — removes the race but makes the
  customer wait on a queue for an answer the agent must give now.

## Consequences

- One more state to handle everywhere (cancel and reschedule refuse while
  `confirming`).
- The confirm path makes one extra Graph read for the post-write check.
- `backend/tests/test_booking_race.py` stages each interleaving with a Graph fake
  that can pause inside a call, crash after creating, or add a competing event.

## Interview question this answers

"How do you make sure a booking is written exactly once?" — Three layers. A
state-machine lease taken with an optimistic-concurrency write decides who may
write; the write itself is idempotent (a PATCH of the hold, or a create with a
deterministic transactionId) so retries are safe; and a check after the write
settles races with writers I do not control, with a tie-break both sides agree
on. I found the original bug by reading the code, reproduced it with a probe,
and wrote a test that pauses the first caller inside Graph, which is the
interleaving the old test could never produce.
