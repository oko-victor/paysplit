"""Provider-neutral webhook verification and event normalization.

Only test-mode Paystack signatures are accepted by this assessment build.
Events are recorded for later reconciliation; they do not credit a ledger
or trigger transfers by themselves.
"""
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class NormalizedWebhookEvent:
    provider: str
    event_key: str
    event_type: str
    external_reference: str | None
    amount_kobo: int | None
    currency: str | None
    payload_sha256: str


class WebhookVerificationError(ValueError):
    pass


def verify_paystack_test_signature(
    raw_body: bytes, signature: str | None, secret_key: str | None
) -> None:
    if not secret_key or not secret_key.startswith("sk_test_"):
        raise WebhookVerificationError("Paystack test-mode secret is not configured")
    if not signature:
        raise WebhookVerificationError("Missing Paystack signature")

    expected = hmac.new(
        secret_key.encode("utf-8"), raw_body, hashlib.sha512
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise WebhookVerificationError("Invalid Paystack signature")


def normalize_paystack_event(raw_body: bytes) -> NormalizedWebhookEvent:
    try:
        payload: dict[str, Any] = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WebhookVerificationError("Webhook body must be valid JSON") from error

    event_type = payload.get("event")
    data = payload.get("data")
    if not isinstance(event_type, str) or not isinstance(data, dict):
        raise WebhookVerificationError("Webhook event is missing required fields")

    reference = data.get("reference")
    if reference is not None and not isinstance(reference, str):
        raise WebhookVerificationError("Webhook reference must be text")

    amount = data.get("amount")
    if amount is not None and (isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0):
        raise WebhookVerificationError("Webhook amount must be a positive integer in kobo")

    currency = data.get("currency")
    if currency is not None and not isinstance(currency, str):
        raise WebhookVerificationError("Webhook currency must be text")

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
    )
