"""Secret app settings fail closed when a Key Vault reference does not resolve."""

import pytest

from receptionist.sms import MockSmsProvider, WebhookSignatureError
from receptionist.util import secret_setting

UNRESOLVED = "@Microsoft.KeyVault(VaultName=kv-example;SecretName=sms-webhook-secret)"


def test_resolved_secret_is_returned(monkeypatch):
    monkeypatch.setenv("SMS_WEBHOOK_SECRET", "s3cret")
    assert secret_setting("SMS_WEBHOOK_SECRET") == "s3cret"


def test_unresolved_key_vault_reference_reads_as_unset(monkeypatch):
    monkeypatch.setenv("SMS_WEBHOOK_SECRET", UNRESOLVED)
    assert secret_setting("SMS_WEBHOOK_SECRET") == ""


def test_missing_secret_reads_as_unset(monkeypatch):
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    assert secret_setting("TWILIO_AUTH_TOKEN") == ""


def test_webhook_signed_with_reference_text_is_rejected(monkeypatch):
    """The reference text is public in the repo; it must never work as an HMAC key."""
    monkeypatch.setenv("SMS_WEBHOOK_SECRET", UNRESOLVED)
    provider = MockSmsProvider()
    body = b'{"from": "+15555550100", "body": "YES"}'
    forged = MockSmsProvider.sign(UNRESOLVED, body)
    with pytest.raises(WebhookSignatureError):
        provider.parse_inbound({"x-mock-signature": forged}, body, "https://example.test/api/sms/inbound", {})
