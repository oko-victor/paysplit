"""Authenticated encryption for bank account details stored in the database."""
import base64
import binascii
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

_PREFIX = "enc:v1:"
_AAD = b"paysplit-bank-details:v1"
_URLSAFE_BASE64 = re.compile(r"^[A-Za-z0-9_-]*={0,2}$")


def _decode_urlsafe_base64(value: str) -> bytes:
    """Decode padded or unpadded URL-safe Base64 without ignoring junk bytes."""
    if not _URLSAFE_BASE64.fullmatch(value) or len(value.rstrip("=")) % 4 == 1:
        raise ValueError("invalid URL-safe Base64")
    unpadded = value.rstrip("=")
    padding_length = len(value) - len(unpadded)
    if padding_length and (
        len(value) % 4 != 0 or padding_length != (-len(unpadded) % 4)
    ):
        raise ValueError("invalid URL-safe Base64 padding")
    padded = unpadded + "=" * (-len(unpadded) % 4)
    decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
    if base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != unpadded:
        raise ValueError("non-canonical URL-safe Base64")
    return decoded


def _key_bytes() -> bytes | None:
    configured = settings.field_encryption_key
    if not configured:
        if settings.app_env.lower() == "production":
            raise RuntimeError("FIELD_ENCRYPTION_KEY is required in production")
        return None
    try:
        key = _decode_urlsafe_base64(configured)
    except (ValueError, binascii.Error) as error:
        raise RuntimeError("FIELD_ENCRYPTION_KEY must be URL-safe base64") from error
    if len(key) != 32:
        raise RuntimeError("FIELD_ENCRYPTION_KEY must decode to exactly 32 bytes")
    return key


def require_field_encryption_key() -> None:
    """Fail application startup if field encryption is not safely configured."""
    _key_bytes()


def encrypt_field(value: str | None) -> str | None:
    if value is None:
        return None
    key = _key_bytes()
    if key is None:
        return value
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), _AAD)
    encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")
    return f"{_PREFIX}{encoded}"


def decrypt_field(value: str | None) -> str | None:
    if value is None or not value.startswith(_PREFIX):
        return value
    key = _key_bytes()
    if key is None:
        raise RuntimeError("FIELD_ENCRYPTION_KEY is required to read encrypted bank details")
    encoded = value[len(_PREFIX):]
    try:
        blob = _decode_urlsafe_base64(encoded)
        if len(blob) < 12 + 16:
            raise ValueError("ciphertext is too short")
        return AESGCM(key).decrypt(blob[:12], blob[12:], _AAD).decode("utf-8")
    except (ValueError, binascii.Error, InvalidTag, UnicodeDecodeError) as error:
        raise RuntimeError("Stored bank details could not be decrypted") from error
