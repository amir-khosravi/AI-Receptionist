"""The booking lifecycle around the happy path: customer notices, cancel, reschedule,
calendar holds, re-checks before dispatch, clarification texts and the emergency path."""

from datetime import timedelta

import pytest
from support import (
    CUSTOMER,
    DAY,
    JOHN,
    MICHAEL,
    NOW,
    drain_outbound,
    ev,
    reply,
    sent_to,
    status_of,
    to_awaiting,
    to_proposed,
)

from receptionist import models as m
from receptionist.sms import DeliveryUpdate, InboundSms
from receptionist.util import normalize_phone


def confirmed(wf, **overrides):
    token, phone = to_proposed(wf, **overrides)
    assert wf.confirm_booking(token, phone, True, "c")["confirmed"] is True
    drain_outbound(wf)
    return token, phone


# --------------------------------------------------------------------------- #
# customer notices
# --------------------------------------------------------------------------- #


def test_customer_is_told_when_a_time_is_proposed_and_when_it_is_booked(wf):
    token, phone = to_proposed(wf)
    drain_outbound(wf)
    proposed = sent_to(wf, CUSTOMER)
    assert len(proposed) == 1 and "Michael can come on Wed Sep 16 at 5:30 PM" in proposed[0]
    assert "NX-" not in proposed[0]  # the tracking reference is never texted
    wf.confirm_booking(token, phone, True, "c")
    drain_outbound(wf)
    assert "booked" in sent_to(wf, CUSTOMER)[-1]


def test_customer_without_sms_consent_gets_no_text_and_it_is_audited(wf):
    token, _ = to_proposed(wf, sms_consent=False)
    drain_outbound(wf)
    assert sent_to(wf, CUSTOMER) == []
    events = wf.store.query("RequestEvents", f"PartitionKey eq '{status_of(wf, token)['RowKey']}'")
    assert any(e["kind"] == "customer_notice_skipped" for e in events)


def test_customer_is_told_when_nobody_can_take_the_job(wf):
    token, _phone, _ = to_awaiting(wf)
    reply(wf, MICHAEL, "No")
    drain_outbound(wf)
    reply(wf, JOHN, "No")
    drain_outbound(wf)
    assert status_of(wf, token)["status"] == m.FAILED
    assert "office will call you back" in sent_to(wf, CUSTOMER)[-1]


def test_hold_expiry_is_terminal_releases_the_hold_and_tells_both_sides(wf):
    token, _phone = to_proposed(wf)
    drain_outbound(wf)
    assert len(wf.graph.booked()) == 1
    wf.clock_obj.now = NOW + timedelta(hours=13)
    wf.expire_requests()
    drain_outbound(wf)
    assert status_of(wf, token)["status"] == m.EXPIRED
    assert m.TRANSITIONS[m.EXPIRED] == set()
    assert wf.graph.booked() == []
    assert "released" in sent_to(wf, CUSTOMER)[-1] and "released" in sent_to(wf, MICHAEL)[-1]


# --------------------------------------------------------------------------- #
# cancel and reschedule
# --------------------------------------------------------------------------- #


def test_cancel_a_confirmed_booking_removes_the_event_and_tells_everyone(wf):
    token, phone = confirmed(wf)
    entity = status_of(wf, token)
    out = wf.cancel_booking(token, phone)
    assert out["status"] == m.CANCELLED and out["cancelled"] is True
    drain_outbound(wf)
    assert wf.graph.booked() == [] and entity["graph_event_id"] in wf.graph.deleted
    assert "cancelled by the customer" in sent_to(wf, MICHAEL)[-1]
    assert "cancelled" in sent_to(wf, CUSTOMER)[-1]
    booking = wf.store.get("Bookings", entity["RowKey"], entity["booking_id"])
    assert booking["cancelled_at"]
    with pytest.raises(m.WorkflowError):
        wf.cancel_booking(token, phone)  # terminal now


def test_cancel_while_waiting_tells_the_technician_holding_the_offer(wf):
    token, phone, _ = to_awaiting(wf)
    wf.cancel_booking(token, phone)
    drain_outbound(wf)
    assert "cancelled" in sent_to(wf, MICHAEL)[-1]
    assert reply(wf, MICHAEL, "yes")["ignored"] == "no_pending_request"  # a late yes books nothing


def test_reschedule_a_confirmed_booking_moves_it_and_asks_the_same_technician_first(wf):
    token, phone = confirmed(wf)
    old = status_of(wf, token)
    out = wf.reschedule_booking(token, phone, "2026-09-17", "16:00", "20:00", "c")
    assert out["rescheduled"] is True and out["status"] == m.AWAITING_TECHNICIAN and out["technician"] == "Michael"
    drain_outbound(wf)
    new = status_of(wf, token)
    assert new["reply_code"] != old["reply_code"] and new["service_date"] == "2026-09-17"
    assert old["graph_event_id"] in wf.graph.deleted and wf.graph.booked() == []
    michael = sent_to(wf, MICHAEL)
    assert "being moved" in michael[-2] and new["reply_code"] in michael[-1] and "Thu Sep 17" in michael[-1]
    # and the new time can be booked as usual
    reply(wf, MICHAEL, "5pm")
    assert wf.confirm_booking(token, phone, True, "c")["confirmed"] is True


def test_reschedule_into_a_window_nobody_can_do_leaves_the_booking_alone(wf):
    token, phone = confirmed(wf)
    before = status_of(wf, token)
    with pytest.raises(m.WorkflowError) as e:
        wf.reschedule_booking(token, phone, "2026-09-20", "09:00", "12:00", "c")  # Sunday
    assert e.value.code == "no_availability"
    after = status_of(wf, token)
    assert after["status"] == m.CONFIRMED and after["graph_event_id"] == before["graph_event_id"]
    drain_outbound(wf)
    assert wf.graph.deleted == []


# --------------------------------------------------------------------------- #
# calendar hold and re-checks
# --------------------------------------------------------------------------- #


def test_proposal_puts_a_tentative_hold_that_other_requests_see_as_busy(wf):
    to_proposed(wf)
    holds = wf.graph.booked()
    assert len(holds) == 1 and holds[0]["showAs"] == "tentative" and holds[0]["subject"].startswith("[NX HOLD]")
    assert "Ali" not in holds[0]["subject"]
    # a second job whose window is now fully held is not even offered to Michael
    token2, _, sent2 = to_awaiting(wf, customer_name="Second Customer")
    assert sent2["technician"] == "John"
    assert "fully_booked" in str(
        wf.store.query("RequestEvents", f"PartitionKey eq '{status_of(wf, token2)['RowKey']}'")
    )
    # with room elsewhere in the window he is asked, but cannot propose into the held slot
    token2, _, _ = to_awaiting(wf, customer_name="Third Customer", preferred_time_from="12:00")
    out = reply(wf, MICHAEL, f"{status_of(wf, token2)['reply_code']} 6pm")
    assert out["note"] == "slot_busy"
    drain_outbound(wf)
    assert "already busy" in sent_to(wf, MICHAEL)[-1]


def test_yes_takes_the_first_free_slot_in_the_window(wf):
    wf.graph.add("cal_michael", "Other job", f"{DAY}T16:00:00", f"{DAY}T17:00:00")
    token, phone = to_proposed(wf, body="Yes")
    assert wf.get_service_request_status(token, phone)["proposed_time"]["start"] == "2026-09-16 17:00"


def test_next_technician_is_rechecked_before_being_texted(wf):
    token, _phone, _ = to_awaiting(wf)
    # John was free at matching time, then called in sick
    wf.graph.events["cal_john"].append(ev("SICK", f"{DAY}T00:00:00", "2026-09-17T00:00:00", all_day=True))
    reply(wf, MICHAEL, "No")
    drain_outbound(wf)
    entity = status_of(wf, token)
    assert entity["status"] == m.FAILED and entity["skipped_technicians"] == "tech_john"
    assert sent_to(wf, JOHN) == []


def test_unclear_reply_gets_a_clarification_text_and_it_is_capped(wf):
    token, _phone, _ = to_awaiting(wf)
    for i in range(4):
        reply(wf, MICHAEL, "ok 9", message_id=f"m{i}")
    drain_outbound(wf)
    clarifications = [b for b in sent_to(wf, MICHAEL) if "outside the customer's window" in b]
    assert len(clarifications) == 2
    assert status_of(wf, token)["status"] == m.AWAITING_TECHNICIAN


def test_inbound_retry_after_a_crash_is_not_dropped(wf, monkeypatch):
    _token, _phone, _ = to_awaiting(wf)
    message = InboundSms("mock", "SMcrash", normalize_phone(MICHAEL), None, "5:30 PM", "2026-09-16T17:00:00Z")
    original = wf._accept_offer

    def crash(*args, **kwargs):
        raise RuntimeError("worker died")

    monkeypatch.setattr(wf, "_accept_offer", crash)
    with pytest.raises(RuntimeError):
        wf.handle_inbound(message)
    monkeypatch.setattr(wf, "_accept_offer", original)
    assert wf.handle_inbound(message)["intent"] == "propose"  # the queue retry is processed
    assert wf.handle_inbound(message) == {"duplicate": True}  # and only then deduplicated


def test_timeout_moves_to_technician_timed_out_then_on(wf):
    token, phone, _ = to_awaiting(wf)
    wf.clock_obj.now = NOW + timedelta(minutes=31)
    wf.expire_requests()
    events = wf.store.query("RequestEvents", f"PartitionKey eq '{status_of(wf, token)['RowKey']}'")
    assert any(e["to_status"] == m.TECHNICIAN_TIMED_OUT for e in events)
    assert wf.get_service_request_status(token, phone)["technician"] == "John"


def test_poison_message_fails_an_open_request_but_never_a_booking(wf):
    token, _phone, _ = to_awaiting(wf)
    request_id = status_of(wf, token)["RowKey"]
    assert wf.fail_request(request_id, "poison_message") is True
    assert status_of(wf, token)["status"] == m.FAILED
    token2, _phone2 = confirmed(wf, customer_name="Booked Customer", preferred_date="2026-09-17")
    assert wf.fail_request(status_of(wf, token2)["RowKey"], "poison_message") is False
    assert status_of(wf, token2)["status"] == m.CONFIRMED


# --------------------------------------------------------------------------- #
# emergencies
# --------------------------------------------------------------------------- #


def test_emergency_texts_two_technicians_alerts_the_owner_and_first_yes_wins(wf, monkeypatch):
    monkeypatch.setenv("OWNER_ALERT_PHONE", "+14165550000")
    token, phone, sent = to_awaiting(wf, is_emergency=True)
    assert sent["technicians_contacted"] == 2 and sent["technician"] is None
    assert any(b.startswith("URGENT") for b in sent_to(wf, MICHAEL))
    assert any(b.startswith("URGENT") for b in sent_to(wf, JOHN))
    assert "EMERGENCY" in sent_to(wf, "+14165550000")[0]
    entity = status_of(wf, token)
    assert entity["expires_at"] == "2026-09-16T16:05:00Z"  # 5-minute reply deadline

    reply(wf, JOHN, "Yes")
    later = reply(wf, MICHAEL, "Yes")
    drain_outbound(wf)
    assert later["ignored"] == "no_pending_request"
    assert "taken by another technician" in sent_to(wf, MICHAEL)[-1]
    status = wf.get_service_request_status(token, phone)
    assert status["technician"] == "John" and status["hold_expires"] == "2026-09-16 13:00"


def test_emergency_waits_for_the_other_technician_after_one_declines(wf):
    token, _phone, _ = to_awaiting(wf, is_emergency=True)
    reply(wf, MICHAEL, "No")
    drain_outbound(wf)
    entity = status_of(wf, token)
    assert entity["status"] == m.AWAITING_TECHNICIAN and entity["offered_technicians"] == "tech_john"
    reply(wf, JOHN, "6pm")
    assert status_of(wf, token)["status"] == m.TECHNICIAN_PROPOSED_TIME


# -- one phone shared by several technicians, and delivery receipts ----------------------------


def test_a_reply_from_a_shared_phone_reaches_the_technician_who_holds_the_offer(wf):
    for tech in wf.technicians():
        wf.store.update("Technicians", tech | {"phone": JOHN})  # John is first in the table, Michael gets the job
    token, phone, _ = to_awaiting(wf)

    reply(wf, JOHN, "5:30 PM")

    entity = status_of(wf, token, phone)
    assert entity["status"] == m.TECHNICIAN_PROPOSED_TIME
    assert entity["assigned_technician_id"] == "tech_michael"


def test_stop_from_a_shared_phone_opts_out_everyone_on_it(wf):
    for tech in wf.technicians():
        wf.store.update("Technicians", tech | {"phone": JOHN})
    token, phone, _ = to_awaiting(wf)

    reply(wf, JOHN, "STOP")
    before = len(wf.sms.sent)
    drain_outbound(wf)

    assert all(tech["sms_opt_out"] for tech in wf.technicians())
    assert status_of(wf, token, phone)["status"] == m.FAILED
    assert [s for s in wf.sms.sent[before:] if s["to"] == JOHN] == []


def test_a_delivery_receipt_is_stored_on_its_message(wf):
    to_awaiting(wf)
    sent = wf.sms.sent[-1]

    wf.record_delivery("whatsapp", DeliveryUpdate(sent["id"], "failed", "131047"))
    wf.record_delivery("whatsapp", DeliveryUpdate("unknown'id", "read"))

    [attempt] = wf.store.query("SmsMessages", f"provider_message_id eq '{sent['id']}'")
    assert (attempt["status"], attempt["error"]) == ("failed", "131047")


def test_two_replies_at_once_keep_the_hold_and_do_not_report_our_own_hold_as_busy(wf):
    token, phone, _ = to_awaiting(wf)
    entity = status_of(wf, token, phone)
    # An unreadable message is handled while the calendar hold of the next one is being written.
    wf.graph.on_create = lambda event: wf._clarify(wf._request(entity["RowKey"]), {"RowKey": "tech_michael"}, "")

    reply(wf, MICHAEL, "5:30 PM")

    entity = status_of(wf, token, phone)
    assert entity["status"] == m.TECHNICIAN_PROPOSED_TIME
    assert entity["clarifications_sent"] == 1
    assert len(wf.graph.booked()) == 1
    assert wf.graph.booked()[0]["id"] == entity["hold_event_id"]
    drain_outbound(wf)
    assert not any("already busy" in body for body in sent_to(wf, MICHAEL))
    assert len(wf.graph.booked()) == 1
