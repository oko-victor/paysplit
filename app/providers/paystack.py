"""Paystack test-mode API client for account setup and transaction verification."""
from urllib.parse import quote, urlparse

import httpx

from app.core.config import settings


class PaystackProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        error_code: str | None = None,
    ):
        self.retryable = retryable
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(message)


class PaystackClient:
    """Small server-side Paystack adapter that refuses live credentials."""

    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _configuration(self) -> tuple[str, str]:
        key = settings.paystack_secret_key
        if not key or not key.startswith("sk_test_"):
            raise PaystackProviderError(
                "Paystack test-mode credentials are not configured", retryable=True
            )
        parsed = urlparse(settings.paystack_base_url)
        if parsed.scheme != "https" or parsed.hostname != "api.paystack.co":
            raise PaystackProviderError(
                "Paystack API URL must use https://api.paystack.co", retryable=True
            )
        return settings.paystack_base_url.rstrip("/"), key

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        params: dict | None = None,
    ) -> dict:
        base_url, key = self._configuration()
        try:
            with httpx.Client(
                timeout=15.0,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = client.request(
                    method,
                    f"{base_url}/{path.lstrip('/')}",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=body,
                    params=params,
                )
        except httpx.TimeoutException as error:
            raise PaystackProviderError("Paystack request timed out", retryable=True) from error
        except httpx.HTTPError as error:
            raise PaystackProviderError("Paystack could not be reached", retryable=True) from error

        if response.is_error:
            retryable = response.status_code == 429 or response.status_code >= 500
            error_code = None
            if method.upper() == "POST" and path.strip("/") == "transfer":
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = None
                provider_message = (
                    error_payload.get("message", "")
                    if isinstance(error_payload, dict)
                    else ""
                )
                normalized_message = (
                    provider_message.casefold()
                    if isinstance(provider_message, str)
                    else ""
                )
                if "reference" in normalized_message and any(
                    phrase in normalized_message
                    for phrase in ("already exists", "unique reference", "duplicate")
                ):
                    retryable = True
                    error_code = "duplicate_transfer_reference"
            raise PaystackProviderError(
                f"Paystack request was rejected (HTTP {response.status_code})",
                retryable=retryable,
                status_code=response.status_code,
                error_code=error_code,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise PaystackProviderError(
                "Paystack returned an invalid response", retryable=True
            ) from error
        if not isinstance(payload, dict) or payload.get("status") is not True:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise PaystackProviderError(
                f"Paystack request was rejected (HTTP {response.status_code})",
                retryable=retryable,
                status_code=response.status_code,
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise PaystackProviderError(
                "Paystack response is missing transaction data", retryable=True
            )
        return data

    def create_customer(self, *, email: str, first_name: str, last_name: str, phone: str) -> dict:
        return self._request(
            "POST",
            "customer",
            body={
                "email": email,
                "first_name": first_name,
                "last_name": last_name,
                "phone": phone,
                "metadata": {"application": "paysplit"},
            },
        )

    def fetch_customer(self, email_or_code: str) -> dict:
        return self._request("GET", f"customer/{quote(email_or_code, safe='@.+-_')}")

    def create_dedicated_account(self, customer_code: str) -> dict:
        return self._request(
            "POST",
            "dedicated_account",
            body={"customer": customer_code, "preferred_bank": "test-bank"},
        )

    def verify_transaction(self, reference: str) -> dict:
        return self._request("GET", f"transaction/verify/{quote(reference, safe='')}")

    def resolve_bank_account(self, *, account_number: str, bank_code: str) -> dict:
        return self._request(
            "GET",
            "bank/resolve",
            params={"account_number": account_number, "bank_code": bank_code},
        )

    def create_transfer_recipient(
        self, *, name: str, account_number: str, bank_code: str
    ) -> dict:
        return self._request(
            "POST",
            "transferrecipient",
            body={
                "type": "nuban",
                "name": name,
                "account_number": account_number,
                "bank_code": bank_code,
                "currency": "NGN",
            },
        )

    def initiate_transfer(
        self,
        *,
        amount_kobo: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> dict:
        return self._request(
            "POST",
            "transfer",
            body={
                "source": "balance",
                "amount": amount_kobo,
                "currency": "NGN",
                "recipient": recipient_code,
                "reference": reference,
                "reason": reason[:100],
            },
        )

    def verify_transfer(self, reference: str) -> dict | None:
        try:
            return self._request("GET", f"transfer/verify/{quote(reference, safe='')}")
        except PaystackProviderError as error:
            if error.status_code == 404:
                return None
            # Verification errors must never release a ledger reservation: the
            # transfer may already have been accepted by Paystack.
            raise PaystackProviderError(
                str(error), retryable=True, status_code=error.status_code
            ) from error


paystack = PaystackClient()
