"""HMAC request signing between the engine and the MT5 gateway.

Both sides share a secret key. Every request carries a timestamp and an
HMAC-SHA256 signature over the method, path (with query), timestamp and a
hash of the body. The gateway rejects missing or wrong signatures and any
request more than ``MAX_SKEW_SECONDS`` old or ahead, which limits replay.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

TIMESTAMP_HEADER = "X-Carter-Timestamp"
SIGNATURE_HEADER = "X-Carter-Signature"
MAX_SKEW_SECONDS = 30
MIN_KEY_LENGTH = 32


class SignatureError(Exception):
    pass


def generate_key() -> str:
    return secrets.token_urlsafe(48)


def _check_key(key: str) -> bytes:
    if len(key) < MIN_KEY_LENGTH:
        raise ValueError(f"gateway key must be at least {MIN_KEY_LENGTH} characters")
    return key.encode()


def _message(method: str, path_with_query: str, timestamp: str, body: bytes) -> bytes:
    body_hash = hashlib.sha256(body).hexdigest()
    return "\n".join([method.upper(), path_with_query, timestamp, body_hash]).encode()


def sign(key: str, method: str, path_with_query: str, timestamp: int, body: bytes = b"") -> str:
    msg = _message(method, path_with_query, str(timestamp), body)
    return hmac.new(_check_key(key), msg, hashlib.sha256).hexdigest()


def verify(
    key: str,
    method: str,
    path_with_query: str,
    timestamp_header: str | None,
    signature_header: str | None,
    body: bytes,
    now: float,
) -> None:
    """Raise SignatureError unless the request is correctly signed and fresh."""
    if not timestamp_header or not signature_header:
        raise SignatureError("missing signature")
    try:
        timestamp = int(timestamp_header)
    except ValueError:
        raise SignatureError("bad timestamp") from None
    if abs(now - timestamp) > MAX_SKEW_SECONDS:
        raise SignatureError("stale or future timestamp")
    expected = sign(key, method, path_with_query, timestamp, body)
    if not hmac.compare_digest(expected, signature_header):
        raise SignatureError("bad signature")
