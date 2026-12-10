"""Paystack test-mode webhook verification and minimal event normalization."""
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from app.core.encryption import decrypt_field, encrypt_field


_SENSITIVE_EVENT_FIELDS = {
    "dedicated_account_number",
    "dedicated_account_name",
}
_SHA512_HEX = re.compile(r"^[0-9a-fA-F]{128}$")


def protect_webhook_data(data: dict[str, Any]) -> dict[str, Any]:
    """Encrypt bank details before normalized events are persisted as JSON."""
    protected = dict(data)
    for field in _SENSITIVE_EVENT_FIELDS:
        value = protected.get(field)
        if isinstance(value, str):
            protected[field] = encrypt_field(value)
    return protected


def restore_webhook_data(data: dict[str, Any]) -> dict[str, Any]:
    """Decrypt webhook bank details for short-lived reconciliation use."""
    restored = dict(data)
    for field in _SENSITIVE_EVENT_FIELDS:
        value = restored.get(field)
        if isinstance(value, str):
            restored[field] = decrypt_field(value)
    return restored


@dataclass(frozen=True)
class NormalizedWebhookEvent:
    provider: str
    event_key: str
    event_type: str
    external_reference: str | None
    amount_kobo: int | None
    currency: str | None
    payload_sha256: str
    normalized_data: dict[str, Any]


class WebhookVerificationError(ValueError):
    pass


def verify_paystack_test_signature(
    raw_body: bytes,
    signature: str | None,
    secret_key: str | None,
    *,
    signing_secret: str | None = None,
    now: int | None = None,
) -> None:
    """Verify Paystack's timestamped signing secret or legacy test-key HMAC.

    The current ``Paystack-Signature`` format is preferred. The deprecated
    ``X-Paystack-Signature`` remains supported during account migration.
    """
    if not signature:
        raise WebhookVerificationError("Missing Paystack signature")

    if signature.startswith("t="):
        secrets = [s.strip() for s in (signing_secret or "").split(",") if s.strip()]
        if not secrets or any(not value.startswith("whsec_") for value in secrets):
            raise WebhookVerificationError("Paystack webhook signing secret is not configured")
        values: dict[str, list[str]] = {}
        for part in signature.split(","):
            key, separator, value = part.strip().partition("=")
            if separator:
                values.setdefault(key, []).append(value)
        timestamps = values.get("t", [])
        if (
            len(timestamps) != 1
            or len(timestamps[0]) > 12
            or not timestamps[0].isascii()
            or not timestamps[0].isdigit()
        ):
            raise WebhookVerificationError("Invalid Paystack signature timestamp")
        timestamp = int(timestamps[0])
        if abs((int(time.time()) if now is None else now) - timestamp) > 300:
            raise WebhookVerificationError("Paystack signature timestamp is outside the allowed window")
        signed_payload = timestamps[0].encode("ascii") + b"." + raw_body
        signatures = []
        for value in values.get("v1", []):
            _, separator, digest = value.partition(":")
            if separator and _SHA512_HEX.fullmatch(digest):
                signatures.append(digest)
        if not signatures:
            raise WebhookVerificationError("Missing Paystack v1 signature")
        valid = False
        for secret in secrets:
            expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha512).hexdigest()
            valid = any(hmac.compare_digest(expected, candidate) for candidate in signatures) or valid
        if not valid:
            raise WebhookVerificationError("Invalid Paystack signature")
        return

    if not secret_key or not secret_key.startswith("sk_test_"):
        raise WebhookVerificationError("Paystack test-mode secret is not configured")
    expected = hmac.new(secret_key.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
    if not _SHA512_HEX.fullmatch(signature) or not hmac.compare_digest(expected, signature):
        raise WebhookVerificationError("Invalid Paystack signature")


def _text(value: Any, max_length: int = 160) -> str | None:
    return value[:max_length] if isinstance(value, str) and value else None


def normalize_paystack_event(raw_body: bytes) -> NormalizedWebhookEvent:
    try:
        payload: dict[str, Any] = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WebhookVerificationError("Webhook body must be valid JSON") from error
    if not isinstance(payload, dict):
        raise WebhookVerificationError("Webhook body must be a JSON object")

    event_type = payload.get("event")
    data = payload.get("data")
    if not isinstance(event_type, str) or not isinstance(data, dict):
        raise WebhookVerificationError("Webhook event is missing required fields")

    reference = data.get("reference")
    if reference is not None and not isinstance(reference, str):
        raise WebhookVerificationError("Webhook reference must be text")
    amount = data.get("amount")
    if amount is not None and (
        isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0
    ):
        raise WebhookVerificationError("Webhook amount must be a positive integer in kobo")
    currency = data.get("currency")
    if currency is not None and not isinstance(currency, str):
        raise WebhookVerificationError("Webhook currency must be text")

    customer = data.get("customer")
    if not isinstance(customer, dict):
        customer = {}
    authorization = data.get("authorization")
    if not isinstance(authorization, dict):
        authorization = {}
    dedicated = data.get("dedicated_account")
    if not isinstance(dedicated, dict):
        dedicated = {}
    bank = dedicated.get("bank")
    if not isinstance(bank, dict):
        bank = {}

    # Keep only values needed to match an assignment or reconcile a payment.
    normalized_data = {
        "provider_transaction_id": str(data["id"])[:120] if data.get("id") is not None else None,
        "customer_code": _text(customer.get("customer_code"), 120),
        "domain": _text(data.get("domain"), 20),
        "authorization_channel": _text(authorization.get("channel"), 40),
        "dedicated_account_id": (
            str(dedicated["id"])[:120] if dedicated.get("id") is not None else None
        ),
        "dedicated_account_number": _text(dedicated.get("account_number"), 20),
        "dedicated_account_name": _text(dedicated.get("account_name"), 160),
        "dedicated_bank_name": _text(bank.get("name"), 100),
        "dedicated_account_active": dedicated.get("active") is True,
        "dedicated_account_assigned": dedicated.get("assigned") is True,
    }

    digest = hashlib.sha256(raw_body).hexdigest()
    provider_event_id = data.get("id")
    event_identity = str(provider_event_id) if provider_event_id is not None else (
        reference if reference else digest
    )
    event_key = f"{event_type}:{event_identity}"

    return NormalizedWebhookEvent(
        provider="paystack",
        event_key=event_key[:180],
        event_type=event_type[:80],
        external_reference=reference[:120] if reference else None,
        amount_kobo=amount,
        currency=currency[:3] if currency else None,
        payload_sha256=digest,
        normalized_data=normalized_data,
    )
