"""WhatsApp provider: Cloud API payload, webhook signature and handshake, delivery receipts."""

import json

import pytest

from receptionist.sms import (
    AllowlistSmsProvider,
    MockSmsProvider,
    WebhookSignatureError,
    WhatsAppProvider,
    get_provider,
)

OWNER = "+393331234567"


class Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def provider(response=None):
    return WhatsAppProvider("111", "token", "app-secret", "verify-me", session=Session(response))


def webhook(value, number_id="111"):
    value = {"metadata": {"phone_number_id": number_id, "display_phone_number": "15550001111"}} | value
    raw = json.dumps({"entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
    return {"X-Hub-Signature-256": WhatsAppProvider.sign("app-secret", raw)}, raw


def text(message_id, body):
    return {"id": message_id, "from": "393331234567", "type": "text", "text": {"body": body}}


def test_send_posts_plain_text_to_the_cloud_api():
    wa = provider(Response(200, {"messages": [{"id": "wamid.1"}]}))

    result = wa.send(OWNER, "Job ABCD", "ABCD")

    url, call = wa.session.calls[0]
    assert (result.ok, result.provider_message_id) == (True, "wamid.1")
    assert url.endswith("/111/messages")
    assert call["json"]["to"] == "393331234567"
    assert call["json"]["text"] == {"body": "Job ABCD"}
    assert call["headers"] == {"Authorization": "Bearer token"}


def test_a_refused_send_is_reported_as_failed():
    result = provider(Response(401, {"error": {"code": 190}})).send(OWNER, "x", "ref")

    assert (result.ok, result.error) == (False, "whatsapp_401_190")


def test_every_message_in_a_signed_webhook_is_read():
    headers, raw = webhook({"messages": [text("a", "YES"), text("b", "5:30 PM")]})

    messages = provider().parse_inbound(headers, raw, "", {})

    assert [(m.provider_message_id, m.from_phone, m.body) for m in messages] == [
        ("a", OWNER, "YES"),
        ("b", OWNER, "5:30 PM"),
    ]


def test_a_photo_arrives_as_an_empty_reply_so_the_technician_is_asked_again():
    headers, raw = webhook({"messages": [{"id": "a", "from": "393331234567", "type": "image", "image": {}}]})

    assert provider().parse_inbound(headers, raw, "", {})[0].body == ""


def test_messages_for_another_business_number_are_ignored():
    headers, raw = webhook({"messages": [text("a", "YES")]}, number_id="999")

    assert provider().parse_inbound(headers, raw, "", {}) == []


@pytest.mark.parametrize("signature", [None, "", "sha256=00", "é"])
def test_an_unsigned_or_forged_webhook_is_rejected(signature):
    _, raw = webhook({"messages": [text("a", "YES")]})
    headers = {} if signature is None else {"x-hub-signature-256": signature}

    with pytest.raises(WebhookSignatureError):
        provider().parse_inbound(headers, raw, "", {})


def test_delivery_receipts_carry_the_error_code():
    headers, raw = webhook(
        {
            "statuses": [
                {"id": "wamid.1", "status": "failed", "errors": [{"code": 131047}]},
                {"id": "b", "status": "read"},
            ]
        }
    )

    updates = provider().parse_deliveries(headers, raw)

    assert [(u.provider_message_id, u.status, u.error) for u in updates] == [
        ("wamid.1", "failed", "131047"),
        ("b", "read", None),
    ]


def test_handshake_echoes_the_challenge_only_for_the_right_token():
    query = {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"}

    assert provider().verify_subscription(query) == "42"
    assert provider().verify_subscription(query | {"hub.verify_token": "guess"}) is None
    assert provider().verify_subscription({}) is None


def test_handshake_is_refused_when_no_verify_token_is_configured(monkeypatch):
    monkeypatch.delenv("WHATSAPP_VERIFY_TOKEN", raising=False)
    wa = WhatsAppProvider("111", "token", "app-secret", session=Session(None))

    assert wa.verify_subscription({"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "42"}) is None


def test_selected_by_setting_and_limited_to_the_allowlist(monkeypatch):
    for name, value in {
        "SMS_PROVIDER": "whatsapp",
        "SMS_REAL_ALLOWLIST": OWNER,
        "WHATSAPP_PHONE_NUMBER_ID": "111",
        "WHATSAPP_ACCESS_TOKEN": "token",
        "WHATSAPP_APP_SECRET": "app-secret",
    }.items():
        monkeypatch.setenv(name, value)

    selected = get_provider()

    assert isinstance(selected, AllowlistSmsProvider)
    assert selected.name == "whatsapp"
    assert selected.send("+14165550123", "hello", "ref").status == "mock_sent"
    body = json.dumps({"from": "+14165550123", "body": "YES"}).encode()
    signed = {"X-Mock-Signature": MockSmsProvider.sign("test-secret", body)}
    assert selected.parse_inbound(signed, body, "", {})[0].body == "YES"
