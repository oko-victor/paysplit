import httpx

from app.core.config import settings


class AuthProviderError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class SupabaseAuthProvider:
    """Thin server-side adapter for Supabase Auth.

    Only the project's anon key is used here. The service-role key is never
    needed by these end-user authentication operations.
    """

    def _configuration(self) -> tuple[str, str]:
        if not settings.supabase_url or not settings.supabase_anon_key:
            raise AuthProviderError(503, "Authentication provider is not configured")
        return settings.supabase_url.rstrip("/"), settings.supabase_anon_key

    async def _request(self, method: str, path: str, *, token: str | None = None, body: dict | None = None):
        base_url, anon_key = self._configuration()
        headers = {"apikey": anon_key, "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                response = await client.request(
                    method,
                    f"{base_url}/auth/v1/{path}",
                    headers=headers,
                    json=body,
                )
        except httpx.TimeoutException as error:
            raise AuthProviderError(504, "Authentication provider timed out") from error
        except httpx.HTTPError as error:
            raise AuthProviderError(502, "Authentication provider could not be reached") from error

        try:
            payload = response.json() if response.content else {}
        except ValueError:
            payload = {}

        if response.is_error:
            # Avoid forwarding arbitrary provider payloads that may contain PII.
            raise AuthProviderError(response.status_code, "Authentication request failed")
        if not isinstance(payload, dict):
            raise AuthProviderError(502, "Authentication provider returned an invalid response")
        return payload

    async def sign_up(self, email: str, password: str, first_name: str, last_name: str):
        return await self._request(
            "POST",
            "signup",
            body={
                "email": email,
                "password": password,
                "data": {"first_name": first_name, "last_name": last_name},
            },
        )

    async def sign_in(self, email: str, password: str):
        return await self._request(
            "POST",
            "token?grant_type=password",
            body={"email": email, "password": password},
        )

    async def verify_email(self, token_hash: str):
        return await self._request(
            "POST",
            "verify",
            body={"token_hash": token_hash, "type": "email"},
        )

    async def request_password_reset(self, email: str):
        return await self._request("POST", "recover", body={"email": email})

    async def update_password(self, access_token: str, new_password: str):
        return await self._request(
            "PUT",
            "user",
            token=access_token,
            body={"password": new_password},
        )

    async def get_user(self, access_token: str):
        return await self._request("GET", "user", token=access_token)


supabase_auth = SupabaseAuthProvider()
