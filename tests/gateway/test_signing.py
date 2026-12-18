import pytest

from carter.gateway.signing import SignatureError, generate_key, sign, verify

KEY = generate_key()
NOW = 1_800_000_000


def test_valid_signature_passes() -> None:
    sig = sign(KEY, "GET", "/account", NOW)
    verify(KEY, "GET", "/account", str(NOW), sig, b"", now=NOW + 5)


@pytest.mark.parametrize(
    ("method", "path", "ts", "body", "now", "match"),
    [
        ("GET", "/positions", NOW, b"", NOW, "bad signature"),  # different path
        ("POST", "/account", NOW, b"", NOW, "bad signature"),  # different method
        ("GET", "/account", NOW, b"x", NOW, "bad signature"),  # body changed
        ("GET", "/account", NOW, b"", NOW + 31, "stale"),  # replayed later
        ("GET", "/account", NOW, b"", NOW - 31, "stale"),  # from the future
    ],
)
def test_tampering_and_replay_are_refused(method: str, path: str, ts: int, body: bytes,
                                          now: int, match: str) -> None:
    sig = sign(KEY, "GET", "/account", NOW)
    with pytest.raises(SignatureError, match=match):
        verify(KEY, method, path, str(ts), sig, body, now=now)


def test_missing_headers_and_wrong_key() -> None:
    with pytest.raises(SignatureError, match="missing"):
        verify(KEY, "GET", "/account", None, None, b"", now=NOW)
    sig = sign(generate_key(), "GET", "/account", NOW)
    with pytest.raises(SignatureError, match="bad signature"):
        verify(KEY, "GET", "/account", str(NOW), sig, b"", now=NOW)
    with pytest.raises(ValueError):
        sign("short", "GET", "/", NOW)
