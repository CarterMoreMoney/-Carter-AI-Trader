"""Encrypted storage for the MT5 login and the gateway key (Windows DPAPI).

Secrets are encrypted with Windows' Data Protection API in the *current user*
scope, so only the ``carter`` Windows user on the VPS can decrypt them: not
other users, not a copy of the file on another machine, and never this
repository. An extra application "entropy" value is mixed in, so another
program running as the same user cannot decrypt them by accident either.

On any other operating system these functions refuse to run.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

from carter.gateway.mt5_adapter import Credentials
from carter.gateway.signing import generate_key

ENTROPY = b"carter-ai-trader/dpapi/v1"
CREDENTIALS_FILE = "mt5.credentials"
GATEWAY_KEY_FILE = "gateway.key"
GATEWAY_CONFIG_FILE = "gateway.json"


class UnsupportedPlatform(RuntimeError):
    pass


class CredentialsError(RuntimeError):
    pass


def carter_home() -> Path:
    """``%LOCALAPPDATA%\\Carter`` on Windows, or ``$CARTER_HOME`` if set."""
    override = os.environ.get("CARTER_HOME")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise UnsupportedPlatform("LOCALAPPDATA is not set; this runs on the Windows VPS")
    return Path(local) / "Carter"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _UI_FORBIDDEN = 0x1

    def _to_blob(data: bytes) -> tuple[_Blob, ctypes.Array[ctypes.c_char]]:
        buffer = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer

    def _call(function_name: str, data: bytes) -> bytes:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        blob_in, keep_in = _to_blob(data)
        entropy, keep_entropy = _to_blob(ENTROPY)
        blob_out = _Blob()
        function = getattr(crypt32, function_name)
        if function_name == "CryptProtectData":
            ok = function(ctypes.byref(blob_in), "Carter", ctypes.byref(entropy), None, None,
                          _UI_FORBIDDEN, ctypes.byref(blob_out))
        else:
            ok = function(ctypes.byref(blob_in), None, ctypes.byref(entropy), None, None,
                          _UI_FORBIDDEN, ctypes.byref(blob_out))
        del keep_in, keep_entropy
        if not ok:
            raise CredentialsError(f"{function_name} failed (Windows error "
                                   f"{ctypes.GetLastError()})")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)

    def protect(data: bytes) -> bytes:
        return _call("CryptProtectData", data)

    def unprotect(blob: bytes) -> bytes:
        return _call("CryptUnprotectData", blob)

else:

    def protect(data: bytes) -> bytes:
        raise UnsupportedPlatform("DPAPI encryption is only available on Windows")

    def unprotect(blob: bytes) -> bytes:
        raise UnsupportedPlatform("DPAPI decryption is only available on Windows")


def _write_protected(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(base64.b64encode(protect(payload)).decode("ascii"), encoding="ascii")
    tmp.replace(path)


def _read_protected(path: Path) -> bytes:
    if not path.exists():
        raise CredentialsError(f"{path} does not exist; run the store-credentials step first")
    try:
        return unprotect(base64.b64decode(path.read_text(encoding="ascii"), validate=True))
    except (ValueError, CredentialsError) as exc:
        raise CredentialsError(
            f"cannot decrypt {path}: it was stored by another Windows user or machine, "
            "or the file is damaged"
        ) from exc


def save_credentials(credentials: Credentials, home: Path | None = None) -> Path:
    if credentials.login <= 0 or not credentials.server or not credentials.password:
        raise CredentialsError("login, server and password are all required")
    path = (home or carter_home()) / CREDENTIALS_FILE
    payload = json.dumps({"version": 1, "login": credentials.login, "server": credentials.server,
                          "password": credentials.password}).encode()
    _write_protected(path, payload)
    return path


def load_credentials(home: Path | None = None) -> Credentials:
    data = json.loads(_read_protected((home or carter_home()) / CREDENTIALS_FILE))
    if data.get("version") != 1:
        raise CredentialsError("unsupported credentials file version")
    return Credentials(int(data["login"]), str(data["password"]), str(data["server"]))


def ensure_gateway_key(home: Path | None = None) -> str:
    """Return the gateway's shared key, creating and storing one if none exists."""
    path = (home or carter_home()) / GATEWAY_KEY_FILE
    if path.exists():
        return _read_protected(path).decode()
    key = generate_key()
    _write_protected(path, key.encode())
    return key


def load_gateway_key(home: Path | None = None) -> str:
    """The key from ``CARTER_GATEWAY_KEY`` if set, else the stored one."""
    env = os.environ.get("CARTER_GATEWAY_KEY")
    if env:
        return env
    return _read_protected((home or carter_home()) / GATEWAY_KEY_FILE).decode()
