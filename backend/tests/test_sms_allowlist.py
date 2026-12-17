"""Public-demo SMS mode: real texts only to allowlisted numbers, everything else recorded by the mock."""

import json

import pytest

from receptionist.sms import (
    AllowlistSmsProvider,
    MockSmsProvider,
    SmsSendResult,
    WebhookSignatureError,
    get_provider,
    parse_allowlist,
)

OWNER = "+393331234567"
VISITOR = "+14165550123"


class RecordingRealProvider:
    name = "twilio"

    def __init__(self):
        self.sent = []

    def send(self, to_phone, body, reference):
        self.sent.append(to_phone)
        return SmsSendResult(True, self.name, "SM1", "queued")

    def parse_inbound(self, headers, raw_body, url, query):
        raise WebhookSignatureError("not a Twilio request")

    def parse_status(self, headers, raw_body, url):
        return "SM1", "delivered", None


def demo_provider():
    real = RecordingRealProvider()
    return real, AllowlistSmsProvider(real, MockSmsProvider(webhook_secret="s"), {OWNER})


def test_only_allowlisted_numbers_get_real_texts():
    real, provider = demo_provider()

    owner = provider.send("+39 333 123 4567", "hello", "ref")
    visitor = provider.send(VISITOR, "hello", "ref")

    assert real.sent == ["+39 333 123 4567"]
    assert owner.status == "queued"
    assert visitor.status == "mock_sent"
    assert provider.mock.sent[0]["to"] == VISITOR


def test_simulated_replies_signed_for_the_mock_are_accepted():
    _, provider = demo_provider()
    body = json.dumps({"from": VISITOR, "body": "YES"}).encode()

    messages = provider.parse_inbound(
        {"X-Mock-Signature": MockSmsProvider.sign("s", body)}, body, "https://x/api/sms/inbound", {}
    )

    assert messages[0].from_phone == VISITOR


def test_unsigned_webhooks_are_still_refused():
    _, provider = demo_provider()

    with pytest.raises(WebhookSignatureError):
        provider.parse_inbound({}, b'{"from": "+14165550123", "body": "YES"}', "https://x/api/sms/inbound", {})


def test_provider_specific_calls_reach_the_real_provider():
    _, provider = demo_provider()

    assert provider.name == "twilio"
    assert provider.parse_status({}, b"", "https://x") == ("SM1", "delivered", None)


def test_allowlist_parsing_normalizes_and_drops_invalid_entries():
    assert parse_allowlist(" +39 333 123 4567, 416-555-0123 , nonsense,") == {OWNER, "+14165550123"}
    assert parse_allowlist(None) == set()


def test_provider_selection(monkeypatch):
    monkeypatch.setenv("SMS_PROVIDER", "twilio")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+10000000000")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "tok")
    monkeypatch.setenv("SMS_REAL_ALLOWLIST", OWNER)
    assert isinstance(get_provider(), AllowlistSmsProvider)

    monkeypatch.delenv("SMS_REAL_ALLOWLIST")
    assert get_provider().name == "twilio"
    assert not isinstance(get_provider(), AllowlistSmsProvider)

    monkeypatch.setenv("SMS_PROVIDER", "mock")
    monkeypatch.setenv("SMS_REAL_ALLOWLIST", OWNER)
    assert isinstance(get_provider(), MockSmsProvider)
