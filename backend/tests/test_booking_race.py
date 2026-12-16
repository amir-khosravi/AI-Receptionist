"""Regression tests for the double-booking race and the ways a confirmation can half-finish.

The original bug: caller A took a "confirm lock" that nobody checked, then waited on
Microsoft Graph. Caller B read the row (still awaiting confirmation), took its own lock,
wrote a second Outlook event and confirmed. A then crashed on the ETag conflict even though
its event existed. The old concurrency test passed only because all threads read the row
before anyone wrote. These tests stage the interleavings explicitly.
"""

import threading
from datetime import timedelta

import pytest
from support import DAY, MICHAEL, NOW, drain_outbound, reply, status_of, to_awaiting, to_proposed

from receptionist import models as m
from receptionist.graph import GraphError
from receptionist.workflow import CONFIRM_LEASE_SECONDS


def _confirm_in_thread(wf, token, phone, results):
    def run():
        try:
            results.append(wf.confirm_booking(token, phone, True, "a"))
        except Exception as exc:  # the assertion is on what came back, whatever it is
            results.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_second_caller_backs_off_while_first_is_writing_the_event(wf):
    """The reproduced bug: B arrives while A is inside the Graph call."""
    token, phone = to_proposed(wf)
    entered, release = threading.Event(), threading.Event()
    wf.graph.pause = (entered, release)
    results: list = []
    a = _confirm_in_thread(wf, token, phone, results)
    assert entered.wait(5)

    assert status_of(wf, token)["status"] == m.CONFIRMING
    with pytest.raises(m.WorkflowError) as b:
        wf.confirm_booking(token, phone, True, "b")
    assert b.value.code == "confirmation_in_progress"

    release.set()
    a.join(5)
    assert results[0]["confirmed"] is True and not results[0].get("already_confirmed")
    assert len(wf.graph.booked()) == 1  # one event: the hold, turned into the booking
    assert wf.graph.booked()[0]["showAs"] == "busy"
    # a later call is a harmless no-op
    assert wf.confirm_booking(token, phone, True, "c")["already_confirmed"] is True


def test_concurrent_confirmations_write_one_event(wf):
    token, phone = to_proposed(wf)
    results: list = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        try:
            results.append(wf.confirm_booking(token, phone, True, "c"))
        except m.WorkflowError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wins = [r for r in results if isinstance(r, dict) and r.get("confirmed") and not r.get("already_confirmed")]
    assert len(wins) == 1
    assert all(r == "confirmation_in_progress" or isinstance(r, dict) for r in results)
    assert len(wf.graph.booked()) == 1


def test_crashed_caller_lease_is_taken_over_and_transaction_id_prevents_a_second_event(wf):
    """A writes the event, then dies before saving CONFIRMED. After the lease runs out B
    retries; Graph sees the same transactionId and returns A's event instead of a new one."""
    token, phone, _ = to_awaiting(wf)
    wf.graph.fail_create = GraphError(503, "ServiceUnavailable", "down")
    reply(wf, MICHAEL, "5:30 PM")  # no hold: the booking path has to create the event
    wf.graph.fail_create = None

    def crash(_event):
        raise RuntimeError("worker died after Graph answered")

    wf.graph.on_create = crash
    with pytest.raises(RuntimeError):
        wf.confirm_booking(token, phone, True, "a")
    assert status_of(wf, token)["status"] == m.CONFIRMING and len(wf.graph.created) == 1

    with pytest.raises(m.WorkflowError) as e:  # lease still valid
        wf.confirm_booking(token, phone, True, "b")
    assert e.value.code == "confirmation_in_progress"

    wf.clock_obj.now = NOW + timedelta(seconds=CONFIRM_LEASE_SECONDS + 1)
    out = wf.confirm_booking(token, phone, True, "b")
    assert out["confirmed"] is True
    assert len(wf.graph.created) == 1 and len(wf.graph.booked()) == 1
    assert status_of(wf, token)["graph_event_id"] == wf.graph.created[0]["id"]


def test_timer_hands_a_stale_lease_back_to_the_customer(wf):
    token, phone = to_proposed(wf)
    entity = status_of(wf, token)
    wf._transition(entity, m.CONFIRMING, "confirm_started", {}, lease_id="lease_x", lease_until="2026-09-16T16:01:00Z")
    wf.clock_obj.now = NOW + timedelta(minutes=5)
    wf.expire_requests()
    after = status_of(wf, token)
    assert after["status"] == m.AWAITING_CUSTOMER_CONFIRMATION and after["lease_id"] == ""
    assert wf.confirm_booking(token, phone, True, "c")["confirmed"] is True


def test_final_write_that_loses_to_a_takeover_returns_confirmed_without_deleting(wf):
    """A stalls inside Graph past its lease; B takes over and confirms the same event.
    A's last write then hits the ETag conflict: it must report confirmed, not internal_error,
    and must not delete the event both of them wrote."""
    token, phone = to_proposed(wf)
    entered, release = threading.Event(), threading.Event()
    wf.graph.pause = (entered, release)
    results: list = []
    a = _confirm_in_thread(wf, token, phone, results)
    assert entered.wait(5)

    wf.clock_obj.now = NOW + timedelta(seconds=CONFIRM_LEASE_SECONDS + 1)
    b = wf.confirm_booking(token, phone, True, "b")
    assert b["confirmed"] is True

    release.set()
    a.join(5)
    assert results[0]["confirmed"] is True and results[0]["already_confirmed"] is True
    drain_outbound(wf)
    assert wf.graph.deleted == [] and len(wf.graph.booked()) == 1


def test_conflict_that_appears_after_the_event_is_created_yields_to_the_older_event(wf):
    """Someone else wrote an overlapping event while ours was being created, and theirs is
    older: we give the slot up, delete our event and ask the technician for another time."""
    token, phone, _ = to_awaiting(wf)
    wf.graph.fail_create = GraphError(503, "ServiceUnavailable", "down")
    reply(wf, MICHAEL, "5:30 PM")
    wf.graph.fail_create = None
    wf.get_service_request_status(token, phone)

    def someone_else_books(_ours):
        wf.graph.add(
            "cal_michael", "Office booking", f"{DAY}T18:00:00", f"{DAY}T19:00:00", created="2026-09-16T09:00:00Z"
        )

    wf.graph.on_create = someone_else_books
    with pytest.raises(m.WorkflowError) as e:
        wf.confirm_booking(token, phone, True, "c")
    assert e.value.code == "slot_taken"
    drain_outbound(wf)
    assert [ev["subject"] for ev in wf.graph.booked()] == ["Office booking"]
    assert status_of(wf, token)["status"] == m.AWAITING_TECHNICIAN


def test_newer_overlapping_event_does_not_make_us_yield(wf):
    token, phone, _ = to_awaiting(wf)
    wf.graph.fail_create = GraphError(503, "ServiceUnavailable", "down")
    reply(wf, MICHAEL, "5:30 PM")
    wf.graph.fail_create = None
    wf.get_service_request_status(token, phone)
    wf.graph.on_create = lambda _ours: wf.graph.add(
        "cal_michael", "Late entry", f"{DAY}T18:00:00", f"{DAY}T19:00:00", created="2026-09-16T23:00:00Z"
    )
    assert wf.confirm_booking(token, phone, True, "c")["confirmed"] is True


def test_cancel_and_reschedule_wait_for_a_running_confirmation(wf):
    token, phone = to_proposed(wf)
    entity = status_of(wf, token)
    wf._transition(entity, m.CONFIRMING, "confirm_started", {}, lease_id="l", lease_until="2026-09-16T16:05:00Z")
    for call in (
        lambda: wf.cancel_booking(token, phone),
        lambda: wf.reschedule_booking(token, phone, DAY, "16:00", "20:00", "c"),
    ):
        with pytest.raises(m.WorkflowError) as e:
            call()
        assert e.value.code == "confirmation_in_progress"
